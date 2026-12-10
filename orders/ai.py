"""파서가 비운 칸의 AI 후보.

후보는 확인함에 「AI 후보」로만 보이고 칸을 채우지 않는다. 테넌트 설정의 「AI가 하지 않는 일」
칸은 묻지 않는다. 월 한도는 키트 규칙 `ai.monthly.cost`(테넌트별 값) — 넘으면 후보 없이 파서
초안만 남고, 그달 처음 넘었을 때 테넌트 관리자에게 메일을 보낸다. 비용은 원장에 남는다.

`suggest` 는 키트 사용량 예약이 자기 트랜잭션으로 커밋해야 하므로 바깥 `atomic` 밖에서 부른다.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from django.core.mail import send_mail
from django.db.models import Q
from sandcorp_kit.ai import prompts
from sandcorp_kit.ai import service as ai
from sandcorp_kit.ai.models import AiRun
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import current_tenant
from sandcorp_kit.core.models import Membership
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.perm.models import RoleAssignment

from orders import parser, reference
from orders.models import FlowSettings, LedgerEntry, Message, Paste

PURPOSE = "orders.fill"
ADMIN_ROLES = ("owner", "admin")

prompts.default_prompt(
    PURPOSE,
    system=(
        "농자재 도매상의 주문 메시지에서 비어 있는 칸만 채운다. 거래처·품목은 주어진 목록의 "
        "코드만 쓴다. 확실하지 않으면 null."
    ),
    template=(
        "메시지:\n{{ text }}\n\n거래처 목록(코드 이름):\n{{ customers }}\n\n"
        "품목 목록(코드 이름 규격 단위):\n{{ products }}\n\n채울 칸:\n{{ blanks }}"
    ),
    params={"max_tokens": 512},
    output_schema={
        "type": "object",
        "properties": {
            "customer": {"type": ["string", "null"]},
            "lines": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "line": {"type": "integer"},
                        "code": {"type": ["string", "null"]},
                        "qty": {"type": ["number", "null"]},
                    },
                    "required": ["line"],
                },
            },
        },
        "required": ["lines"],
    },
)


def blanks(draft: parser.Draft, skip: Iterable[str]) -> list[str]:
    """AI에 물을 칸: 파서가 비웠고 설정이 막지 않은 것. `customer`·`item:<줄>`·`qty:<줄>`."""
    skip = set(skip)
    found: list[str] = []
    if draft.kind != "order":
        return found
    if draft.customer.code is None and "customer" not in skip:
        found.append("customer")
    for i, line in enumerate(draft.lines):
        if line.code is None and "item" not in skip:
            found.append(f"item:{i}")
        if line.qty is None and "qty" not in skip:
            found.append(f"qty:{i}")
    return found


def _blank_text(draft: parser.Draft, wanted: list[str]) -> str:
    rows = []
    for name in wanted:
        if name == "customer":
            rows.append("- 거래처")
            continue
        what, _, index = name.partition(":")
        raw = draft.lines[int(index)].raw
        rows.append(f"- {index}줄 {'품목' if what == 'item' else '수량'}: {raw}")
    return "\n".join(rows)


def _number(value: object) -> parser.Number | None:
    if isinstance(value, bool) or not isinstance(value, int | float) or value <= 0:
        return None
    return int(value) if float(value).is_integer() else float(value)


def candidates(ref: parser.Reference, wanted: list[str], answer: object) -> dict[str, Any]:
    """모델 답에서 물은 칸의, 기준 자료에 있는 값만 남긴다."""
    found: dict[str, Any] = {}
    if not isinstance(answer, dict):
        return found
    customer = answer.get("customer")
    if "customer" in wanted and isinstance(customer, str) and ref.customer(customer):
        found["customer"] = [customer]
    lines: dict[str, dict[str, Any]] = {}
    for row in answer.get("lines") or []:
        if not isinstance(row, dict) or not isinstance(row.get("line"), int):
            continue
        index = row["line"]
        one: dict[str, Any] = {}
        code = row.get("code")
        if f"item:{index}" in wanted and isinstance(code, str) and ref.product(code):
            one["code"] = [code]
        qty = _number(row.get("qty"))
        if f"qty:{index}" in wanted and qty is not None:
            one["qty"] = qty
        if one:
            lines[str(index)] = one
    if lines:
        found["lines"] = lines
    return found


def _variables(ref: parser.Reference, draft: parser.Draft, wanted: list[str]) -> dict[str, str]:
    return {
        "text": draft.text,
        "customers": "\n".join(f"{c.code} {c.name}" for c in ref.customers),
        "products": "\n".join(f"{p.code} {p.name} {p.spec} {p.unit}" for p in ref.products),
        "blanks": _blank_text(draft, wanted),
    }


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
    """한도에 걸림 — 원장에 남기고, 그달 처음이면 관리자에게 메일."""
    month = run.month
    first = not LedgerEntry.objects.filter(
        Q(action=LedgerEntry.Action.AI_LIMITED) & Q(data__month=month)
    ).exists()
    LedgerEntry.objects.create(
        action=LedgerEntry.Action.AI_LIMITED,
        actor_id=paste.pasted_by_id,
        paste=paste,
        message=message,
        data={"run": run.pk, "month": month, "mailed": first},
    )
    if first:
        tenant = current_tenant()
        send_mail(
            "AI 사용 한도를 넘었습니다",
            f"{tenant.name}: {month} AI 후보 한도를 넘어 이번 달은 파서 초안만 나옵니다.",
            None,
            admin_emails(),
        )


def suggest(paste: Paste, principal: Principal) -> int:
    """붙여넣은 묶음의 확인 전 건마다 비운 칸의 후보를 묻는다. 후보를 받은 건 수를 돌려준다."""
    settings = FlowSettings.current()
    if not settings.ai_enabled:
        return 0
    ref = reference.current()
    done = 0
    for message in paste.messages.filter(state=Message.State.PENDING):
        draft = parser.draft_from_dict(message.draft)
        wanted = blanks(draft, settings.ai_skip)
        if not wanted:
            continue
        run = ai.run(
            principal,
            PURPOSE,
            variables=_variables(ref, draft, wanted),
            input_ref=f"message:{message.pk}",
        )
        if run.status == AiRun.Status.BUDGET_EXCEEDED:
            _limited(paste, message, run)
            return done  # 이번 묶음의 나머지도 같은 한도에 걸린다
        found = candidates(ref, wanted, (run.output or {}).get("json"))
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
                "asked": wanted,
                "found": found,
            },
        )
        if found:
            message.ai = found
            message.save(update_fields=["ai"])
            done += 1
    return done
