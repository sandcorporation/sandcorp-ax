"""AI 단계: 흐름이 물을 칸을 정하면 후보를 묻고, 월 한도·비용을 원장에 남긴다.

후보는 확인함에 「AI 후보」로만 보이고 칸을 채우지 않는다. 테넌트 설정의 「AI가 하지 않는 일」
칸은 묻지 않는다. 월 한도는 키트 규칙 `ai.monthly.cost`(테넌트별 값) — 넘으면 후보 없이 흐름
초안만 남고, 그달 처음 넘었을 때 테넌트 관리자에게 메일을 보낸다.

`suggest` 는 키트 사용량 예약이 자기 트랜잭션으로 커밋해야 하므로 바깥 `atomic` 밖에서 부른다.
"""

from __future__ import annotations

from django.db.models import Q
from sandcorp_kit.ai import service as ai
from sandcorp_kit.ai.models import AiRun
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import current_tenant
from sandcorp_kit.core.models import Membership
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.perm.models import RoleAssignment

from accounts import mailing
from intake import flows
from intake.models import FlowSettings, LedgerEntry, Message, Paste

ADMIN_ROLES = ("owner", "admin")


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


def _limited(paste: Paste, message: Message, run: AiRun) -> None:
    """한도에 걸림 — 원장에 남기고, 그달 아직 메일이 닿지 않았으면 관리자에게 메일.

    메일이 실패하면 원장 줄에 `mail_failed` 를 남기고, 다음에 한도에 걸릴 때 다시 보낸다.
    """
    month = run.month
    first = not LedgerEntry.objects.filter(
        Q(action=LedgerEntry.Action.AI_LIMITED) & Q(data__month=month) & Q(data__mailed=True)
    ).exists()
    entry = LedgerEntry.objects.create(
        action=LedgerEntry.Action.AI_LIMITED,
        actor_id=paste.pasted_by_id,
        paste=paste,
        message=message,
        data={"run": run.pk, "month": month, "mailed": first},
    )
    if first:
        tenant = current_tenant()
        sent = mailing.send(
            "AI 사용 한도를 넘었습니다",
            f"{tenant.name}: {month} AI 후보 한도를 넘어 이번 달은 초안만 나옵니다.",
            admin_emails(),
            target_type="intake.ledgerentry",
            target_id=entry.pk,
        )
        if not sent:
            entry.data = {**entry.data, "mailed": False, "mail_failed": True}
            entry.save(update_fields=["data"])


def suggest(paste: Paste, principal: Principal) -> int:
    """붙여넣은 묶음의 확인 전 건마다 흐름이 정한 칸의 후보를 묻는다. 받은 건 수를 돌려준다."""
    settings = FlowSettings.current()
    if not settings.ai_enabled:
        return 0
    flow = flows.get(paste.flow)
    done = 0
    for message in paste.messages.filter(state=Message.State.PENDING):
        ask = flow.ai_ask(message, settings.ai_skip)
        if ask is None or not ask.wanted:
            continue
        run = ai.run(
            principal, ask.purpose, variables=ask.variables, input_ref=f"message:{message.pk}"
        )
        if run.status == AiRun.Status.BUDGET_EXCEEDED:
            _limited(paste, message, run)
            return done  # 이번 묶음의 나머지도 같은 한도에 걸린다
        found = flow.ai_found(ask, (run.output or {}).get("json"))
        LedgerEntry.objects.create(
            at=now(),
            action=LedgerEntry.Action.AI_SUGGESTED,
            actor_id=paste.pasted_by_id,
            paste=paste,
            message=message,
            data={
                "run": run.pk,
                "status": run.status,
                "cost_usd": str(run.cost_usd),
                "asked": ask.wanted,
                "found": found,
            },
        )
        if found:
            message.ai = found
            message.save(update_fields=["ai"])
            done += 1
    return done
