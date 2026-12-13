"""건 카드의 거래처 부분과 [같음]·[장부에 쓰기](명세 #215 3·6절).

- `part`: 그 건이 묶인 새 거래처 제안 → 카드의 요약·단추. [같음]은 후보가 하나인 제안됨,
  [장부에 쓰기]는 코드가 있는 새 거래처(제안됨·초안)에만 붙는다. 코드가 빈칸이거나 후보가 여럿이면
  웹에서 정한다.
- `press`: 전이는 `orders` 의 함수가 한다. 권한 없음·거절·「이미 …」는 누른 사람에게만 보인다.

단추 값은 믿지 않는다 — 제안은 kit 가 찾은 카드의 건에서 찾는다.
"""

from __future__ import annotations

from django.utils import timezone
from sandcorp_kit.core.errors import NotPermitted, Rejected
from sandcorp_kit.core.scopes import has_scope
from sandcorp_kit.slack.cards import CardAction, CardResult

from intake import slack_cases
from intake.models import LedgerEntry, Message
from intake.slack_card import CustomerPart
from orders import customers, ledger_writes
from orders.models import Customer
from proposals.models import CustomerProposal
from proposals.services import CONFIRM_SCOPE, WRITE_SCOPE
from proposals.transitions import STOP_LABELS, Event, Refusal, State

BUTTONS = ("same", "write")
NO_CONFIRM = "권한이 없습니다"
NO_WRITE = "권한 없음 · 거래처 장부 쓰기 권한이 필요합니다"
NO_HELPER = "도우미 없음"
GONE = "처리하지 못했습니다."


def part(message: Message) -> CustomerPart | None:
    proposal = customers.of(message.pk)
    if proposal is None or message.state == Message.State.SKIPPED:
        return None
    state = State(proposal.state)
    if state is State.MATCHED:
        found = Customer.objects.filter(code=proposal.waiting_code).first()
        name = f"{found.name}({found.code})" if found else proposal.waiting_code
        return CustomerPart(notes=(_joined("맞춤 끝", name, _who(proposal, Event.MATCH)),))
    if state in (State.APPLIED, State.DISCARDED):
        return None
    panel = customers.panels([message.pk])[message.pk]
    # 확인해 둔 건은 거래처를 기다리는 초안에서만 단추가 남는다.
    waiting = message.state in Message.OPEN or state is State.DRAFT
    if state is State.PROPOSED and proposal.candidates:
        reasons = panel.evidence
        return CustomerPart(
            head=panel.sentence,
            detail=reasons[0] if reasons else "",
            notes=(f"근거 {len(reasons)}",) if len(reasons) > 1 else (),
            button="same" if panel.only and message.state in Message.OPEN else None,
        )
    detail = " · ".join(p for p in (panel.name, str(proposal.draft.get("phone") or "")) if p)
    code = str(proposal.draft.get("code") or "")
    if state in (State.PROPOSED, State.DRAFT):
        notes = [f"묶인 건 {panel.bundled}"] if panel.bundled > 1 else []
        if proposal.evidence:
            notes.append(f"근거: {proposal.evidence[0]}")
        notes.append(f"코드 제안 {code}" if code else "코드 빈칸")
        return CustomerPart(
            head="새 거래처",
            detail=detail,
            notes=(" · ".join(notes),),
            button="write" if code and waiting else None,
        )
    if state is State.WRITING:
        who = _who(proposal, Event.WRITE, Event.RESEND)
        line = _joined(state.label, f"{who} 장부에 쓰기" if who else "", proposal.waiting_code)
    elif state is State.STOPPED:
        why = STOP_LABELS.get(proposal.stop_reason, proposal.stop_reason)
        line = _joined(f"{state.label}: {why}", proposal.waiting_code)
    else:
        line = _joined(state.label, proposal.waiting_code)
    return CustomerPart(head="새 거래처", detail=detail, notes=(line,))


def press(action: CardAction, message: Message) -> CardResult:
    """[같음]·[장부에 쓰기] 한 번. 늦게 누른 쪽은 「이미 …」를 받고 카드는 지금 상태로 그린다."""
    scopes = action.principal.scopes
    writing = action.action == "write"
    if not has_scope(scopes, WRITE_SCOPE if writing else CONFIRM_SCOPE):
        raise NotPermitted(NO_WRITE if writing else NO_CONFIRM)
    proposal = customers.of(message.pk)
    if proposal is None:
        raise Rejected(GONE)
    by = action.membership.user
    if writing:
        if not customers.has_helper():
            raise Rejected(NO_HELPER)
        result = ledger_writes.write(proposal.pk, {}, by=by, scopes=scopes)
    else:
        if len(proposal.candidates) != 1:
            raise Rejected(GONE)
        code = str(proposal.candidates[0]["code"])
        result = customers.match(
            proposal.pk, code, by=by, scopes=scopes, principal=action.principal
        )
    if result is None:
        return CardResult(action.action)
    if result.refusal != Refusal.ALREADY:
        raise Rejected(result.reason)
    proposal.refresh_from_db()
    return CardResult("already", _already(proposal, result.reason))


def _already(proposal: CustomerProposal, reason: str) -> str:
    if proposal.state == State.WRITING:
        return _joined("이미 쓰는 중입니다", _who(proposal, Event.WRITE, Event.RESEND))
    return reason


def _who(proposal: CustomerProposal, *events: Event) -> str:
    """그 사건을 마지막으로 낸 사람과 시각."""
    entry = (
        LedgerEntry.objects.filter(
            action=LedgerEntry.Action.PROPOSAL_MOVED,
            data__proposal=proposal.pk,
            data__event__in=[e.value for e in events],
        )
        .select_related("actor")
        .order_by("-at", "-id")
        .first()
    )
    if entry is None or entry.actor is None:
        return ""
    return f"{slack_cases.person(entry.actor)} {timezone.localtime(entry.at):%H:%M}"


def _joined(*parts: str) -> str:
    return " · ".join(p for p in parts if p)
