"""제안 만들기와 전이. 상태를 바꾸는 길은 `apply` 하나다.

`apply` 는 제안 행을 잠근 채 `transitions.next_state` 를 부른다 — 단추를 두 번 누르거나 두 사람이
같이 눌러도 늦은 쪽은 앞의 결과를 보고 「이미 …」를 받는다. 일감 만들기·도우미 결과·사본 대조는
부르는 쪽이 같은 트랜잭션에서 한다.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from datetime import timedelta

from django.contrib.auth.base_user import AbstractBaseUser
from django.db import IntegrityError, transaction
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.errors import NotFound
from sandcorp_kit.core.scopes import has_scope

from connector import jobs
from connector.models import Job, SnapshotRow
from intake.models import LedgerEntry, Message
from proposals.models import CustomerProposal, ProposalMessage
from proposals.transitions import (
    NOT_SEEN,
    OPEN,
    TWO_ROWS,
    Context,
    Event,
    Move,
    Refusal,
    Rejected,
    State,
    next_state,
    suggest_code,
)

CONFIRM_SCOPE = "intake.confirm"
WRITE_SCOPE = "ledger_customer.write"
SHEET = "customers"  # 거래처 사본 키
AFTER_WRITE = timedelta(minutes=10)  # 도우미가 쓴 줄이 사본에 보일 시한
AFTER_PERSON = timedelta(days=7)  # 사람이 장부에 넣는 코드를 기다리는 시한
_BY_PERSON = (Event.REGISTER_LATER, Event.MANUAL, Event.FIX_CODE)


@transaction.atomic
def propose(
    *,
    name_key: str,
    messages: Sequence[Message],
    phone: str = "",
    branch: str = CustomerProposal.Branch.NEW,
    candidates: Sequence[Mapping[str, object]] = (),
    evidence: Sequence[str] = (),
    draft: dict[str, str] | None = None,
) -> CustomerProposal:
    """제안됨 상태의 제안을 만들고 건들을 묶는다."""
    proposal = CustomerProposal.objects.create(
        name_key=name_key,
        phone=phone,
        branch=branch,
        candidates=list(candidates),
        evidence=list(evidence),
        draft=draft or {},
    )
    for message in messages:
        ProposalMessage.objects.create(proposal=proposal, message=message)
    LedgerEntry.objects.create(
        at=proposal.created_at,
        action=LedgerEntry.Action.PROPOSAL_MADE,
        data={
            "proposal": proposal.pk,
            "branch": branch,
            "messages": [m.pk for m in messages],
        },
    )
    return proposal


@transaction.atomic
def apply(
    proposal_id: str,
    event: Event,
    *,
    by: AbstractBaseUser | None = None,
    scopes: Collection[str] = (),
    code: str = "",
    reason: str = "",
    job_id: str = "",
) -> tuple[CustomerProposal, Move | Rejected]:
    """사건 하나를 제안에 적용한다. 거절이면 아무것도 바뀌지 않는다.

    - 사람 사건: `by` 와 그 사람의 `scopes`. 코드를 받는 사건은 `code`.
    - 일감 결과(`JOB_DONE`·`JOB_FAILED`): `job_id`. 실패 까닭은 `reason`(`transitions.EXISTS`
      나 도우미가 보고한 글).
    - 사본 사건(`COPY_ONE`·`COPY_MANY`): 사본에서 본 `code`.

    `WRITE`·`RESEND` 는 `job` 을 비운다 — 부른 쪽이 같은 트랜잭션에서 새 일감을 만들어 넣는다.
    """
    proposal = CustomerProposal.objects.select_for_update().filter(pk=proposal_id).first()
    if proposal is None:
        raise NotFound("제안이 없다")
    code = code.strip()
    before = State(proposal.state)
    discarding = before is State.WRITING and event is Event.DISCARD
    ctx = Context(
        can_confirm=has_scope(scopes, CONFIRM_SCOPE),
        can_write=has_scope(scopes, WRITE_SCOPE),
        code=code,
        waiting_code=proposal.waiting_code,
        code_in_copy=bool(code) and _in_copy(code),
        code_in_open=bool(code) and _in_open(code, proposal.pk),
        stop_reason=proposal.stop_reason,
        job_matches=bool(job_id) and job_id == proposal.job_id,
        job_closable=discarding and _closable(proposal.job_id),
        deadline_passed=proposal.deadline is not None and proposal.deadline <= now(),
    )
    result = next_state(before, event, ctx)
    if isinstance(result, Rejected):
        return proposal, result
    if discarding and proposal.job_id:
        jobs.close(proposal.job_id)
    _change(proposal, event, result.state, code, reason)
    try:
        with transaction.atomic():
            proposal.save()
    except IntegrityError:  # 다른 제안이 같은 코드를 막 잡았다
        if not (code and _in_open(code, proposal.pk)):
            raise
        proposal.refresh_from_db()
        return proposal, Rejected(Refusal.DUPLICATE_CODE, f"코드 {code} 는 이미 있습니다")
    LedgerEntry.objects.create(
        at=proposal.updated_at,
        action=LedgerEntry.Action.PROPOSAL_MOVED,
        actor_id=by.pk if by else None,
        data={
            "proposal": proposal.pk,
            "event": event.value,
            "from": before.value,
            "to": result.state.value,
            "code": proposal.waiting_code,
            "reason": proposal.stop_reason,
        },
    )
    return proposal, result


def _change(proposal: CustomerProposal, event: Event, to: State, code: str, reason: str) -> None:
    """받아들인 전이가 바꾸는 칸."""
    proposal.state, proposal.updated_at = to, now()
    if event in (Event.MATCH, Event.WRITE, *_BY_PERSON):
        proposal.waiting_code = code
    if event in (Event.WRITE, Event.RESEND):
        proposal.job = None
    proposal.stop_reason = ""
    if to is State.STOPPED:
        stops = {Event.COPY_MANY: TWO_ROWS, Event.DEADLINE: NOT_SEEN}
        proposal.stop_reason = stops.get(event) or reason[:500] or "도우미가 쓰지 못했습니다."
    proposal.deadline = None
    if to is State.AWAITING_COPY:
        proposal.deadline = proposal.updated_at + (
            AFTER_PERSON if event in _BY_PERSON else AFTER_WRITE
        )


def _closable(job_id: str | None) -> bool:
    """일감이 대기·집힘이면 잠가 둔다. 도우미 보고가 잠근 중이면 기다리지 않고 못 닫음으로 본다
    — 보고 쪽은 일감 → 제안 순서로 잠그므로 여기서 기다리면 교착이다."""
    if job_id is None:
        return True
    waiting = Job.objects.select_for_update(skip_locked=True).filter(
        pk=job_id, status__in=(Job.Status.OPEN, Job.Status.LEASED)
    )
    return waiting.first() is not None


def _in_copy(code: str) -> bool:
    return SnapshotRow.objects.filter(snapshot__sheet=SHEET, key=code).exists()


def _in_open(code: str, proposal_id: str = "") -> bool:
    others = CustomerProposal.objects.filter(state__in=OPEN, waiting_code=code)
    return others.exclude(pk=proposal_id).exists()


def code_taken(code: str, proposal_id: str = "", *, check_copy: bool = True) -> bool:
    """그 코드를 새 거래처에 못 쓰는가 — 사본에 있거나 다른 열린 제안이 기다린다.

    「직접 넣음」·「코드 고치기」는 `check_copy=False`(사본에 있는 것이 정상이다).
    """
    code = code.strip()
    return (check_copy and _in_copy(code)) or _in_open(code, proposal_id)


def propose_code() -> str:
    """사본 코드와 열린 제안의 코드(기다리는 코드·초안 코드)에서 다음 코드. 못 읽으면 빈칸."""
    codes = list(SnapshotRow.objects.filter(snapshot__sheet=SHEET).values_list("key", flat=True))
    for waiting, draft in CustomerProposal.objects.filter(state__in=OPEN).values_list(
        "waiting_code", "draft"
    ):
        codes += [waiting, str(draft.get("code") or "")]
    return suggest_code(codes)
