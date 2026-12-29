"""AI 단계: 흐름이 물을 칸을 정하면 후보를 묻고, 월 한도·비용을 원장에 남긴다.

후보는 확인할 건에 「AI 후보」로만 보이고 칸을 채우지 않는다. 테넌트 설정의 「AI가 하지 않는 일」
칸은 묻지 않는다. 월 한도는 키트 규칙 `ai.monthly.cost`(테넌트별 값) — 넘으면 AI 를 부르지 않아
받은 글만 남고(사람이 채운다), 그달 처음 넘었을 때 테넌트 관리자에게 메일을 보낸다.

붙여넣기 요청은 묶음마다 키트 Outbox 일감 하나(`queue`)만 남기고 바로 돌아간다. `kit_worker` 가
그 일감으로 `suggest` 를 부른다 — 키트 사용량 예약이 자기 트랜잭션으로 커밋해야 하므로 바깥
`atomic` 밖이다. 일감이 다시 돌아도 이미 결과(후보·한도)가 남은 건은 다시 묻지 않는다.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import asdict, dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any

from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from sandcorp_kit.ai import service as ai
from sandcorp_kit.ai.models import AiRun
from sandcorp_kit.core import outbox
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import current_tenant
from sandcorp_kit.core.models import Membership, Outbox
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.perm.models import RoleAssignment

from accounts import mailing
from accounts.money import LIMIT_STOPS, monthly_limit
from intake import flows, report
from intake.card_hooks import ai_limit, cases_ready
from intake.models import FlowSettings, LedgerEntry, Message, Paste

ADMIN_ROLES = ("owner", "admin")
TOPIC = "intake.ai.suggest"
LIMIT_MAIL_TOPIC = "intake.ai.limit_mail"
ATTEMPTS = 3  # 1분·5분 뒤 다시 — 그래도 안 되면 확인할 건에 「후보 없음」으로 남는다
NEAR = Decimal("0.8")  # 한도 근접 알림


def admin_emails() -> list[str]:
    """문맥 테넌트의 활성 소유자·관리자 메일."""
    tenant = current_tenant()
    memberships = Membership.objects.filter(
        tenant=tenant, status=Membership.Status.ACTIVE
    ).values_list("pk", flat=True)
    users = RoleAssignment.objects.filter(
        membership_id__in=list(memberships), role__key__in=ADMIN_ROLES
    ).values_list("membership__user__email", flat=True)
    return sorted({e for e in users if e})


def limited(
    paste: Paste, message: Message, run: AiRun, rest: list[str], *, reading: bool = False
) -> None:
    """한도에 걸림 — 원장에 남기고, 그달 아직 메일이 닿지 않았으면 관리자에게 메일.

    원장 줄의 `mailed` 표시·메일 일감·채널 카드는 함께 남거나 함께 안 남는다. 메일이 실패하면
    원장 줄에 `mail_failed` 를 남기고(`limit_mail_undelivered`), 다음에 한도에 걸릴 때 다시 보낸다.
    """
    month = run.month
    first = not LedgerEntry.objects.filter(
        Q(action=LedgerEntry.Action.AI_LIMITED) & Q(data__month=month) & Q(data__mailed=True)
    ).exists()
    with transaction.atomic():
        entry = LedgerEntry.objects.create(
            action=LedgerEntry.Action.AI_LIMITED,
            actor_id=paste.pasted_by_id,
            paste=paste,
            message=message,
            data={
                "run": run.pk,
                "month": month,
                "mailed": first,
                "messages": [message.pk, *rest],
                **({"read": True} if reading else {}),  # 읽기의 까닭은 건에 있다(`statuses`)
            },
        )
        if first:
            mailing.queue(
                LIMIT_MAIL_TOPIC,
                "월 AI 한도를 넘었습니다",
                f"{current_tenant().name}: {month} 월 AI 한도를 넘었습니다. {LIMIT_STOPS}",
                admin_emails(),
                target_type="intake.ledgerentry",
                target_id=entry.pk,
                key=str(entry.pk),
            )
            # 관리자 채널이 있으면 메일과 함께 — 달마다 한 번은 받는 쪽이 지킨다
            ai_limit(100, month)


def limit_mail_undelivered(row: Outbox) -> None:
    """한도 메일이 가지 못했다 — 그달 「보냈음」 표시를 거둔다."""
    entry = LedgerEntry.objects.filter(pk=row.payload["target_id"]).first()
    if entry is not None:
        entry.data = {**entry.data, "mailed": False, "mail_failed": True}
        entry.save(update_fields=["data"])


def usage_recorded(at: datetime) -> None:
    """AI 사용을 원장에 남겼다 — 그달 비용이 월 한도의 80% 이상이면 근접 알림 자리를 부른다."""
    limit = monthly_limit()
    month = timezone.localdate(at).replace(day=1)
    if limit and report.ai_cost(month) >= limit * NEAR:
        ai_limit(80, month.strftime("%Y-%m"))


def _handled(paste: Paste) -> set[str]:
    """이미 AI 결과(후보 기록·한도로 멈춤)가 남은 건."""
    entries = LedgerEntry.objects.filter(
        paste=paste,
        action__in=(LedgerEntry.Action.AI_SUGGESTED, LedgerEntry.Action.AI_LIMITED),
    ).values_list("message_id", "data")
    done: set[str] = set()
    for message_id, data in entries:
        done.add(message_id)
        done.update((data or {}).get("messages", []))
    return done


def _asks(paste: Paste, settings: FlowSettings) -> list[tuple[Message, flows.AiAsk]]:
    """묶음의 확인 전 건 중 AI 에 물을 칸이 있고 아직 결과가 없는 것."""
    flow = flows.for_paste(paste)
    handled = _handled(paste)
    asks = []
    for message in paste.messages.filter(state=Message.State.PENDING).order_by("position"):
        if message.pk in handled:
            continue
        ask = flow.ai_ask(message, settings.ai_skip)
        if ask is not None and ask.wanted:
            asks.append((message, ask))
    return asks


def _answered(purpose: str, input_ref: str) -> AiRun | None:
    """AI 는 답했는데 원장에 쓰기 전에 죽은 건 — 같은 건을 다시 묻지(과금하지) 않고 그 답을 쓴다."""
    return (
        AiRun.objects.filter(
            purpose=purpose,
            input_ref=input_ref,
            status__in=(AiRun.Status.OK, AiRun.Status.REFUSED),
        )
        .order_by("-created_at")
        .first()
    )


def suggest(paste: Paste, principal: Principal) -> int:
    """붙여넣은 묶음의 확인 전 건마다 흐름이 정한 칸의 후보를 묻는다. 받은 건 수를 돌려준다."""
    settings = FlowSettings.current(flows.for_paste(paste).key)
    if not settings.ai_enabled:
        return 0
    flow = flows.for_paste(paste)
    asks = _asks(paste, settings)
    done = 0
    for i, (message, ask) in enumerate(asks):
        run = _answered(ask.purpose, f"message:{message.pk}") or ai.run(
            principal,
            ask.purpose,
            variables=ask.variables,
            input_ref=f"message:{message.pk}",
            thinking=ask.thinking,
        )
        if run.status == AiRun.Status.BUDGET_EXCEEDED:
            # 이번 묶음의 나머지도 같은 한도에 걸린다 — 그 건들도 한도로 멈춘 것으로 남긴다.
            limited(paste, message, run, [m.pk for m, _ in asks[i + 1 :]])
            return done
        found = flow.ai_found(ask, (run.output or {}).get("json"))
        with transaction.atomic():  # 원장 줄이 있는 건은 다시 묻지 않는다 — 후보와 함께 남긴다
            entry = LedgerEntry.objects.create(
                at=now(),
                action=LedgerEntry.Action.AI_SUGGESTED,
                actor_id=paste.pasted_by_id,
                paste=paste,
                message=message,
                data={
                    "run": run.pk,
                    "status": run.status,
                    "error_code": run.error_code,
                    "cost_usd": str(run.cost_usd),
                    "asked": ask.wanted,
                    "found": found,
                },
            )
            if found:
                message.ai = found
                message.save(update_fields=["ai"])
                done += 1
        usage_recorded(entry.at)  # 저장 뒤 — 알림이 실패하거나 끊겨도 후보는 남는다
    return done


def ready(paste: Paste, ids: Sequence[str] | None = None) -> None:
    """AI 후보 채움·읽기가 끝났다(또는 물을 것이 없다) — 확인할 건을 카드에 넣을 자리.

    읽는 중인 건은 건너뛴다. `ids` 를 주면 그 건들만."""
    with transaction.atomic():
        found = paste.messages.select_related("paste").filter(state__in=Message.OPEN)
        if ids is not None:
            found = found.filter(pk__in=ids)
        messages = list(found.exclude(reading__in=Message.BUSY).order_by("position"))
        for message in messages:
            flows.of(message).on_ready(message)
        cases_ready(messages)


def queue(paste: Paste, principal: Principal) -> Outbox | None:
    """붙여넣은 묶음의 AI 일(읽기 또는 후보 채움)을 워커 일감으로 — 요청은 AI 를 부르지 않는다.

    물을 것이 없으면 일감 없이 바로 카드 자리(`ready`)로 간다."""
    if flows.for_paste(paste).queue_read(paste, principal):
        return None
    settings = FlowSettings.current(flows.for_paste(paste).key)
    asks = _asks(paste, settings) if settings.ai_enabled else []
    if not asks:
        ready(paste)
        return None
    payload = {
        "paste": paste.pk,
        "messages": [m.pk for m, _ in asks],
        "principal": principal_data(principal),
    }
    return outbox.enqueue(TOPIC, payload, idempotency_key=paste.pk, max_attempts=ATTEMPTS)


def principal_data(principal: Principal) -> dict[str, Any]:
    """일감에 싣는 모양(`principal_from` 의 짝)."""
    return {**asdict(principal), "scopes": sorted(principal.scopes)}


def principal_from(data: dict[str, Any]) -> Principal:
    return Principal(**{**data, "scopes": frozenset(data.get("scopes", []))})


class SuggestHandler:
    """Outbox `intake.ai.suggest` 처리기. `suggest` 가 끝난 건을 건너뛰므로 다시 불러도 된다."""

    def send(self, row: Outbox) -> None:
        paste = Paste.objects.filter(pk=row.payload["paste"]).first()
        if paste is not None:
            suggest(paste, principal_from(row.payload["principal"]))
            ready(paste)

    def lookup(self, row: Outbox) -> outbox.Seen:
        return outbox.Seen.NOT_FOUND

    def failed(self, row: Outbox, error: str) -> None:
        # 건은 확인 전 그대로 — 확인할 건이 일감 상태로 이유를 보인다. 카드는 후보 없이 넣는다.
        paste = Paste.objects.filter(pk=row.payload["paste"]).first()
        if paste is not None:
            ready(paste)


@dataclass(frozen=True)
class Status:
    """확인할 건 하나의 AI 단계. `working` — 아직 묻는 중, `reason` — 후보를 못 받은 까닭."""

    working: bool = False
    reason: str = ""


LIMITED = "이번 달 AI 한도를 넘어 후보를 찾지 않았습니다."
NO_ANSWER = "AI가 답하지 못했습니다."
JOB_FAILED = "AI 후보 작업이 실패했습니다."
WAITING = (Outbox.Status.PENDING, Outbox.Status.SENDING)
STOPPED = (Outbox.Status.DEAD, Outbox.Status.UNKNOWN)


def statuses(messages: list[Message]) -> dict[str, Status]:
    """건마다 AI 단계 — 원장의 결과가 먼저, 없으면 그 묶음 일감의 상태."""
    pastes = {m.paste_id for m in messages}
    if not pastes:
        return {}
    jobs: dict[str, str] = {}
    for status, payload in Outbox.objects.filter(
        tenant=current_tenant(), topic=TOPIC, idempotency_key__in=pastes
    ).values_list("status", "payload"):
        for message_id in payload.get("messages", []):
            jobs[message_id] = status
    results: dict[str, str] = {}
    entries = LedgerEntry.objects.filter(
        paste_id__in=pastes,
        action__in=(LedgerEntry.Action.AI_SUGGESTED, LedgerEntry.Action.AI_LIMITED),
    ).order_by("at", "id")
    for entry in entries:
        data = entry.data or {}
        if data.get("read"):  # 읽기 호출 — 후보 단계가 아니다
            continue
        if entry.action == LedgerEntry.Action.AI_LIMITED:
            for message_id in data.get("messages", [entry.message_id]):
                results[message_id] = LIMITED
        elif entry.message_id:
            ok = data.get("status") == AiRun.Status.OK
            results[entry.message_id] = "" if ok else NO_ANSWER
    out: dict[str, Status] = {}
    for m in messages:
        if m.pk in results:
            out[m.pk] = Status(reason=results[m.pk])
        elif jobs.get(m.pk) in WAITING and m.state == Message.State.PENDING:
            out[m.pk] = Status(working=True)
        elif jobs.get(m.pk) in STOPPED:
            out[m.pk] = Status(reason=JOB_FAILED)
    return out


def working() -> int:
    """문맥 테넌트에서 아직 AI 후보를 묻는 묶음 수."""
    return Outbox.objects.filter(tenant=current_tenant(), topic=TOPIC, status__in=WAITING).count()
