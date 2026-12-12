"""메일함 연결 — 키트 `kit_mailbox` 의 연결 줄·OAuth 를 화면 말로 옮긴다. 화면은 이것만 부른다.

연결 줄·토큰·state·공급자 호출은 키트 것이다(`sandcorp_kit.mailbox.service`). 여기는 줄을
`Connection` 으로 옮기고, 시작한 화면(테넌트·앱 주소·뜻·연결)을 세션 목록에 적어 두었다가 키트
콜백이 `RETURN_URL?mailbox=…&reason=…&intent=…&connection=…` 로 보내면(`back`) 그 `intent`·
`connection` 에 맞는 시작을 찾아 결과를 그 테넌트 화면에 넘긴다 — 두 탭에서 다른 테넌트를 함께
연결해도 결과가 섞이지 않는다.
모든 함수는 지금 테넌트 문맥에서 부른다 — 다른 테넌트의 연결은 보이지 않는다.
"""

from __future__ import annotations

import time
from contextlib import suppress
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from typing import Literal, cast, get_args

from django.contrib.auth import get_user_model
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import current_tenant, with_tenant
from sandcorp_kit.core.errors import Conflict, KitError, NotFound
from sandcorp_kit.core.models import Membership, Tenant
from sandcorp_kit.mailbox import service
from sandcorp_kit.mailbox.models import MailConnection
from sandcorp_kit.perm.check import current_principal

from connector import replies
from connector.mailbox_out import reads
from intake.models import MailboxAlert, MailboxPoll
from intake.slack_cases import person

type Provider = Literal["google", "microsoft"]
type State = Literal["connected", "needs_reconnect", "disconnected"]
type Failure = Literal[
    "cancelled",
    "state_mismatch",
    "scope_missing",
    "account_taken",
    "provider_error",
    "admin_consent_required",
    "already_connected",
    "account_mismatch",  # 다시 연결·범위 늘리기를 다른 계정으로 허락
    "mailbox_not_configured",  # 그 공급자의 클라이언트 키 쌍이 설정되지 않음
]
type Done = Literal["connected", "reconnected", "read_added", "failed"]
type Intent = Literal["connect", "reconnect", "extend"]

PROVIDER_LABELS: dict[Provider, str] = {"microsoft": "Outlook", "google": "Gmail"}
FAILURES: frozenset[str] = frozenset(get_args(Failure.__value__))
STARTS_KEY = "ax.mailbox.starts"  # 공급자 화면으로 간 시작들(테넌트·앱 주소·뜻·연결), 오래된 것부터
STARTS_KEPT = 10
OUTCOME_KEY = "ax.mailbox.outcome"  # 테넌트 slug → 돌아온 결과(한 번 읽힌다)
# 받는 곳으로 고를 수 없는 폴더 종류(키트 `Folder.kind` — 보낸·임시·정크·지운 편지함)와 그 아래.
SKIP_KINDS = frozenset({"sentitems", "drafts", "junkemail", "deleteditems"})
INTENTS: frozenset[str] = frozenset(get_args(Intent.__value__))
GAP_SHOWN = timedelta(days=7)  # 끊긴 기간 경고를 보이는 동안
_DONE: dict[Intent, Done] = {
    "connect": "connected",
    "reconnect": "reconnected",
    "extend": "read_added",
}


def configured() -> frozenset[str]:
    """키 쌍이 완전히 설정된 공급자(키트 `configured_providers`). 화면은 이 공급자 단추만 보인다."""
    return frozenset(service.configured_providers())


@dataclass(frozen=True)
class Folder:
    id: str
    name: str  # 최상위부터의 경로(「받은 편지함 / 문의」)


class Folders(list[Folder]):
    """받을 폴더 후보. `truncated` 면 키트가 폴더 수·깊이 한도로 일부만 주었다."""

    truncated: bool = False


@dataclass(frozen=True)
class Connection:
    id: str
    provider: Provider
    address: str
    state: State
    can_read: bool  # 받기 범위(`Mail.Read`)를 허락받았나 — Outlook 만
    by: str  # 연결한 사람
    by_active: bool  # 연결한 사람이 아직 활성 멤버인가(퇴사면 경고만)
    at: datetime | None = None  # 연결한 때
    last_received: datetime | None = None
    reason: str = ""  # needs_reconnect 이유 코드(키트 오류 가름)
    since: datetime | None = None  # needs_reconnect 가 된 때
    gap_days: int = 0  # 시작점이 만료돼 다시 받을 때 끊겨 있던 날 수(`MailboxPoll`)
    gap_at: datetime | None = None  # 그렇게 다시 받은 때 — `GAP_SHOWN` 동안 카드가 알린다

    @property
    def label(self) -> str:
        return PROVIDER_LABELS[self.provider]


@dataclass(frozen=True)
class Outcome:
    """공급자 허락 화면에서 돌아온 결과."""

    done: Done
    address: str = ""
    failure: Failure | None = None
    consent_url: str = ""  # admin_consent_required 일 때 관리자 동의 주소


def days_down(start: datetime | None, end: datetime) -> int:
    """끊긴 날 수 — 끊긴 때부터 지난 온 날(내림). 끊김 카드(「…부터(N일 지남)」)와 다시 받을 때의
    경고(「N일 끊겨」)가 같은 셈을 쓴다(#169)."""
    return (end - start).days if start else 0


def broke_at(connection_id: str) -> datetime | None:
    """그 연결이 마지막으로 끊긴 때 — 키트가 `needs_reconnect` 로 바꾼 때(`reason_at`, 다시
    연결하면 지운다)를 앱이 받아 둔 줄(`MailboxAlert`)."""
    return (
        MailboxAlert.objects.filter(connection_id=connection_id)
        .order_by("-at")
        .values_list("at", flat=True)
        .first()
    )


def _last_received(line: MailConnection) -> datetime | None:
    """폴더 시작점의 마지막 성공(`ok_at`) 가운데 가장 늦은 때."""
    stamps = [
        datetime.fromisoformat(str(entry["ok_at"]))
        for entry in (line.cursors or {}).values()
        if isinstance(entry, dict) and entry.get("ok_at")
    ]
    return max(stamps, default=None)


def _connection(line: MailConnection) -> Connection:
    user = get_user_model().objects.filter(pk=line.connected_by).first()
    active = Membership.objects.filter(
        tenant_id=line.tenant_id, user_id=line.connected_by, status=Membership.Status.ACTIVE
    ).exists()
    provider = cast(Provider, line.provider)
    gap = MailboxPoll.objects.filter(connection_id=line.pk, gap_at__gte=now() - GAP_SHOWN).first()
    return Connection(
        id=line.pk,
        provider=provider,
        address=line.address,
        state=cast(State, line.status),
        can_read=reads(line),
        by=person(user) if user else "",
        by_active=active,
        at=line.connected_at,
        last_received=_last_received(line),
        reason=line.reason,
        since=line.reason_at,
        gap_days=gap.gap_days if gap else 0,
        gap_at=gap.gap_at if gap else None,
    )


def _lines() -> list[MailConnection]:
    """지금 테넌트의 끊지 않은 연결 줄(연결 순). 키트 `GET /kit/mailbox/` 와 같은 줄이다."""
    return list(
        MailConnection.objects.exclude(status=MailConnection.Status.DISCONNECTED).order_by(
            "connected_at", "pk"
        )
    )


def connections() -> list[Connection]:
    """지금 테넌트의 끊지 않은 연결."""
    return [_connection(line) for line in _lines()]


def find(connection_id: str) -> Connection | None:
    """지금 테넌트의 그 연결. 없거나 끊었거나 다른 테넌트 것이면 None."""
    return next((c for c in connections() if c.id == connection_id), None)


_FOLDER_KEEP = 30.0  # 초 — 흐름 설정을 그릴 때마다 연결 수만큼 묻지 않게 읽은 목록을 잠깐 기억한다
_folder_memo: dict[str, tuple[float, Folders]] = {}


def folders(connection_id: str) -> Folders:
    """받을 폴더 후보(키트 `list_folders`, 하위 폴더 포함·경로 이름). 보낸·임시·정크·지운 편지함과
    그 아래는 종류(`kind`)로 뺀다 — 표시 이름은 보지 않는다. 못 읽으면 빈 목록. 읽은 목록은
    잠깐(`_FOLDER_KEEP`) 기억한다(#148-43)."""
    memo = _folder_memo.get(connection_id)
    if memo is not None and time.monotonic() - memo[0] < _FOLDER_KEEP:
        return memo[1]
    got = _read_folders(connection_id)
    if got:
        _folder_memo[connection_id] = (time.monotonic(), got)
    else:
        _folder_memo.pop(connection_id, None)
    return got


def _read_folders(connection_id: str) -> Folders:
    got = Folders()
    line = MailConnection.objects.filter(pk=connection_id).first()
    if line is None:
        return got
    try:
        found = service.list_folders(line)
    except KitError:  # 받기 범위 없음·다시 연결 필요·공급자 일시 오류
        return got
    skipped: set[str] = set()
    for f in found:  # 부모가 앞에 온다
        if f.kind in SKIP_KINDS or f.parent_id in skipped:
            skipped.add(f.id)
            continue
        got.append(Folder(f.id, " / ".join(f.path) or f.name))
        got.truncated = got.truncated or f.truncated
    return got


def start(
    request: HttpRequest,
    provider: Provider,
    *,
    back: str,
    connection_id: str = "",
    read: bool = False,
) -> str:
    """허락 화면 주소(키트 connect·reconnect·extend). `connection_id` 면 그 연결의 다시 연결
    (`read` 면 받기 범위 더하기). 끝나면 `back` 으로 돌아온다. 시작할 수 없으면 빈 문자열."""
    if request.session.session_key is None:
        request.session.save()  # state 는 세션에 묶인다
    principal, key = current_principal(request), request.session.session_key
    intent: Intent = "extend" if read else "reconnect" if connection_id else "connect"
    try:
        if intent == "connect":
            url = service.start_connect(principal, session_key=key, provider=provider)
        elif intent == "extend":
            url = service.start_extend(principal, session_key=key, connection_id=connection_id)
        else:
            url = service.start_reconnect(principal, session_key=key, connection_id=connection_id)
    except KitError:
        return ""
    started = {"slug": current_tenant().slug, "back": back, "intent": intent, "id": connection_id}
    request.session[STARTS_KEY] = [*_starts(request), started][-STARTS_KEPT:]
    return url


def _starts(request: HttpRequest) -> list[dict[str, str]]:
    got = request.session.get(STARTS_KEY)
    return [x for x in got if isinstance(x, dict)] if isinstance(got, list) else []


def outcome(request: HttpRequest) -> Outcome | None:
    """지금 테넌트로 돌아온 결과(한 번만 읽힌다). 없으면 None."""
    shelf = request.session.get(OUTCOME_KEY)
    if not isinstance(shelf, dict) or current_tenant().slug not in shelf:
        return None
    got = shelf.pop(current_tenant().slug)
    request.session[OUTCOME_KEY] = shelf
    return Outcome(**got) if isinstance(got, dict) else None


def disconnect(request: HttpRequest, connection_id: str) -> None:
    """키트 끊기 — 토큰을 지운다(Google 은 철회도). 상태는 disconnected. 그 연결로 보낼 대기
    답장은 곧바로 실패(「연결 끊음」) — 다시 보내기는 보내는 곳을 바꾼 뒤에만."""
    with suppress(NotFound, Conflict):  # 이미 끊겼다
        service.disconnect(current_principal(request), connection_id)
    replies.cut(connection_id)


def _owns(slug: str, connection_id: str) -> bool:
    tenant = Tenant.objects.filter(slug=slug).first()
    if tenant is None:
        return False
    with with_tenant(tenant):
        return MailConnection.objects.filter(pk=connection_id).exists()


def _match(starts: list[dict[str, str]], intent: str, connection_id: str) -> int | None:
    """돌아온 `intent`·`connection` 에 맞는 시작(가장 새것)의 자리. 키트는 state 확인이 지난 뒤에만
    둘을 싣는다 — 다시 연결·늘리기는 시작한 연결로, 새 연결 성공은 만든 줄의 테넌트로, 줄 없이 끝난
    새 연결(취소·이미 연결됨 …)은 가장 새 새 연결 시작으로, 둘 다 없으면(`state_mismatch`) 가장 새
    시작으로 맞춘다."""
    for i in reversed(range(len(starts))):
        s = starts[i]
        if intent and s.get("intent") != intent:
            continue
        if not intent or (intent == "connect" and not connection_id):
            return i
        if intent == "connect" and _owns(str(s.get("slug", "")), connection_id):
            return i
        if intent != "connect" and s.get("id") == connection_id:
            return i
    return None


def _returned(intent: Intent, connection_id: str, query: dict[str, str]) -> Outcome:
    if query.get("mailbox") == "connected":
        line = next((x for x in _lines() if x.pk == connection_id), None)
        if line is not None and intent != "connect":  # 다시 연결 — 미뤄 둔 답장을 곧바로
            replies.hasten(line.pk)
        return Outcome(_DONE[intent], line.address if line else "")
    reason = query.get("reason", "")
    failure = cast(Failure, reason if reason in FAILURES else "provider_error")
    return Outcome("failed", failure=failure, consent_url=query.get("consent_url", ""))


def back(request: HttpRequest) -> HttpResponse:
    """키트 `MAILBOX.RETURN_URL` — 맞는 시작을 찾아 결과를 그 테넌트 몫으로 세션에 남기고 그
    화면으로 보낸다. 맞는 시작이 없으면 첫 화면으로."""
    if not request.user.is_authenticated:
        return HttpResponseRedirect("/", status=303)
    query = request.GET.dict()
    intent, connection_id = query.get("intent", ""), query.get("connection", "")
    starts = _starts(request)
    at = _match(starts, intent if intent in INTENTS else "", connection_id)
    if at is None:
        return HttpResponseRedirect("/", status=303)
    started = starts.pop(at)
    request.session[STARTS_KEY] = starts
    slug, path = str(started.get("slug", "")), str(started.get("back", ""))
    tenant = Tenant.objects.filter(slug=slug).first()
    if tenant is None or not path.startswith(f"/t/{slug}/"):
        return HttpResponseRedirect("/", status=303)
    mine = cast(Intent, started.get("intent", "connect"))
    with with_tenant(tenant):
        got = _returned(mine, connection_id or str(started.get("id", "")), query)
    shelf = request.session.get(OUTCOME_KEY)
    shelf = shelf if isinstance(shelf, dict) else {}
    request.session[OUTCOME_KEY] = shelf | {slug: asdict(got)}
    return HttpResponseRedirect(path, status=303)
