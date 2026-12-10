"""메일함 연결 — 키트 `kit_mailbox` 의 연결 줄·OAuth 를 화면 말로 옮긴다. 화면은 이것만 부른다.

연결 줄·토큰·state·공급자 호출은 키트 것이다(`sandcorp_kit.mailbox.service`). 여기는 줄을
`Connection` 으로 옮기고, 공급자 화면에서 돌아올 앱 주소를 세션에 적어 두었다가 키트 콜백이
`RETURN_URL?mailbox=connected|error&reason=…` 로 보내면(`back`) 결과를 그 화면에 넘긴다.
모든 함수는 지금 테넌트 문맥에서 부른다 — 다른 테넌트의 연결은 보이지 않는다.
"""

from __future__ import annotations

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
from intake.models import MailboxPoll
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
]
type Done = Literal["connected", "reconnected", "read_added", "failed"]
type Intent = Literal["connect", "reconnect", "extend"]

PROVIDER_LABELS: dict[Provider, str] = {"microsoft": "Outlook", "google": "Gmail"}
FAILURES: frozenset[str] = frozenset(get_args(Failure.__value__))
BACK_KEY = "ax.mailbox.back"  # 공급자 화면에서 돌아올 곳(테넌트·앱 주소·무엇을 했나)
OUTCOME_KEY = "ax.mailbox.outcome"  # 돌아온 결과(한 번 읽힌다)
# 받는 곳으로 고를 수 없는 Outlook 폴더(보낸·임시·정크·지운 편지함·보낼 편지함).
SKIP_FOLDERS = frozenset(
    {"sent items", "drafts", "junk email", "deleted items", "outbox", "conversation history"}
    | {"보낸 편지함", "임시 보관함", "정크 메일", "지운 편지함", "보낼 편지함", "대화 기록"}
)
READ_SCOPE = "mail.read"
GAP_SHOWN = timedelta(days=7)  # 끊긴 기간 경고를 보이는 동안
_DONE: dict[Intent, Done] = {
    "connect": "connected",
    "reconnect": "reconnected",
    "extend": "read_added",
}


@dataclass(frozen=True)
class Folder:
    id: str
    name: str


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
    gap_days: int = 0  # 마지막 다시 연결 전 끊겨 있던 날 수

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
        can_read=provider == "microsoft" and READ_SCOPE in {s.lower() for s in line.scopes},
        by=person(user) if user else "",
        by_active=active,
        at=line.connected_at,
        last_received=_last_received(line),
        reason=line.reason,
        since=line.reason_at,
        gap_days=gap.gap_days if gap else 0,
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


def folders(connection_id: str) -> list[Folder]:
    """받을 폴더 후보(키트 `list_folders`). 보낸·임시·정크·지운 편지함은 뺀다. 못 읽으면 빈 목록."""
    line = MailConnection.objects.filter(pk=connection_id).first()
    if line is None:
        return []
    try:
        found = service.list_folders(line)
    except KitError:  # 받기 범위 없음·다시 연결 필요·공급자 일시 오류
        return []
    return [Folder(f.id, f.name) for f in found if f.name.strip().lower() not in SKIP_FOLDERS]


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
    request.session[BACK_KEY] = {
        "slug": current_tenant().slug,
        "back": back,
        "intent": intent,
        "id": connection_id,
        "known": [x.pk for x in _lines()] if intent == "connect" else [],
    }
    return url


def outcome(request: HttpRequest) -> Outcome | None:
    """돌아온 결과(한 번만 읽힌다). 없으면 None."""
    got = request.session.pop(OUTCOME_KEY, None)
    return Outcome(**got) if isinstance(got, dict) else None


def disconnect(request: HttpRequest, connection_id: str) -> None:
    """키트 끊기 — 토큰을 지운다(Google 은 철회도). 상태는 disconnected. 그 연결로 보낼 대기
    답장은 곧바로 실패(「연결 끊음」) — 다시 보내기는 보내는 곳을 바꾼 뒤에만."""
    with suppress(NotFound, Conflict):  # 이미 끊겼다
        service.disconnect(current_principal(request), connection_id)
    replies.cut(connection_id)


def _returned(
    intent: Intent, connection_id: str, known: list[str], query: dict[str, str]
) -> Outcome:
    if query.get("mailbox") == "connected":
        lines = _lines()
        if intent == "connect":  # 키트는 새 줄 id 를 돌려주지 않는다 — 시작 때 없던 줄
            line = next((x for x in lines if x.pk not in known), None)
        else:
            line = next((x for x in lines if x.pk == connection_id), None)
        return Outcome(_DONE[intent], line.address if line else "")
    reason = query.get("reason", "")
    failure = cast(Failure, reason if reason in FAILURES else "provider_error")
    return Outcome("failed", failure=failure, consent_url=query.get("consent_url", ""))


def back(request: HttpRequest) -> HttpResponse:
    """키트 `MAILBOX.RETURN_URL` — 결과를 세션에 남기고 연결을 시작한 앱 화면으로 보낸다."""
    started = request.session.pop(BACK_KEY, None)
    if not isinstance(started, dict) or not request.user.is_authenticated:
        return HttpResponseRedirect("/", status=303)
    slug, path = str(started.get("slug", "")), str(started.get("back", ""))
    tenant = Tenant.objects.filter(slug=slug).first()
    if tenant is None or not path.startswith(f"/t/{slug}/"):
        return HttpResponseRedirect("/", status=303)
    intent = cast(Intent, started.get("intent", "connect"))
    with with_tenant(tenant):
        known = [str(x) for x in started.get("known", [])]
        got = _returned(intent, str(started.get("id", "")), known, request.GET.dict())
    request.session[OUTCOME_KEY] = asdict(got)
    return HttpResponseRedirect(path, status=303)
