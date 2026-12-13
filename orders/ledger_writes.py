"""거래처 장부 쓰기(명세 #215 6절 쓰는 중~반영됨): 「장부에 쓰기」·다시 보내기·직접 넣음·코드
고치기, 도우미 결과, 사본 대조, 시한.

제안이 일감(`Job`)을 직접 들고 상태 정본은 제안이다(`Write` 를 만들지 않는다). 거래처 줄이 사본에
한 줄로 보여 반영됨이 되어야 묶인 주문의 장부 쓰기를 만든다(`customers.release`).

잠금 차례: 일감 → 사본 대조 → 제안 → 건. 버리기만 제안을 잡고 일감을 기다리지 않고 본다.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping

from django.contrib.auth.base_user import AbstractBaseUser
from django.db import connection, transaction
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import current_tenant

from connector import jobs
from connector.models import Job, SnapshotRow
from intake.card_hooks import card_changed
from orders import customers
from proposals import services as proposals
from proposals.models import CustomerProposal
from proposals.transitions import EXISTS, TWO_ROWS, Event, Rejected, State

DIFFERS = "엑셀 줄이 확인한 값과 다릅니다."


# ── 사람의 일 ────────────────────────────────────────────────────────────────────────────


@transaction.atomic
def write(
    proposal_id: str,
    fields: Mapping[str, str],
    *,
    by: AbstractBaseUser,
    scopes: Collection[str],
    keep: Callable[[], None] = customers.nothing,
) -> Rejected | None:
    """「장부에 쓰기」: 거래처 시트에 새 줄을 쓰는 일감 하나. `fields` 는 초안에 덮어쓸 칸이고,
    비우면 초안 그대로 쓴다. 같이 누른 늦은 쪽은 「이미 쓰는 중」을 받는다."""
    held = CustomerProposal.objects.select_for_update().filter(pk=proposal_id).first()
    draft = {**(held.draft if held else {}), **fields}
    proposal, result = proposals.apply(
        proposal_id, Event.WRITE, by=by, scopes=scopes, code=str(draft.get("code") or "")
    )
    if isinstance(result, Rejected):
        return result
    keep()
    proposal.draft = draft
    proposal.save(update_fields=["draft"])
    _send(proposal)
    return None


@transaction.atomic
def resend(proposal_id: str, *, by: AbstractBaseUser, scopes: Collection[str]) -> Rejected | None:
    """다시 보내기: 멈춘 거래처 쓰기를 새 일감으로."""
    proposal, result = proposals.apply(proposal_id, Event.RESEND, by=by, scopes=scopes)
    if isinstance(result, Rejected):
        return result
    _send(proposal)
    return None


def register_later(
    proposal_id: str,
    fields: Mapping[str, str],
    *,
    by: AbstractBaseUser,
    scopes: Collection[str],
    keep: Callable[[], None] = customers.nothing,
) -> Rejected | None:
    """등록 뒤 다시 맞추기: 사람이 장부에 넣을 코드를 기다린다."""
    code = fields.get("code", "")
    return _await_copy(
        proposal_id, Event.REGISTER_LATER, code, fields, by=by, scopes=scopes, keep=keep
    )


def manual(
    proposal_id: str, code: str, *, by: AbstractBaseUser, scopes: Collection[str]
) -> Rejected | None:
    """직접 넣음: 멈춘 거래처를 사람이 장부에 넣었다. 그 코드가 사본에 있으면 바로 반영된다."""
    return _await_copy(proposal_id, Event.MANUAL, code, {}, by=by, scopes=scopes)


def fix_code(
    proposal_id: str, code: str, *, by: AbstractBaseUser, scopes: Collection[str]
) -> Rejected | None:
    """코드 고치기: 사본에서 기다리는 코드를 바꾼다. 시한은 그때부터 다시."""
    return _await_copy(proposal_id, Event.FIX_CODE, code, {}, by=by, scopes=scopes)


@transaction.atomic
def _await_copy(
    proposal_id: str,
    event: Event,
    code: str,
    fields: Mapping[str, str],
    *,
    by: AbstractBaseUser,
    scopes: Collection[str],
    keep: Callable[[], None] = customers.nothing,
) -> Rejected | None:
    _lock_copy()
    proposal, result = proposals.apply(proposal_id, event, by=by, scopes=scopes, code=code)
    if isinstance(result, Rejected):
        return result
    keep()
    if fields:
        proposal.draft = {**proposal.draft, **fields}
        proposal.save(update_fields=["draft"])
    _redraw(proposal)
    _compare(proposal)
    return None


def _send(proposal: CustomerProposal) -> None:
    """제안의 코드·초안으로 거래처 새 줄 일감을 만들어 제안에 맨다. 장부에 열이 없는 칸은
    일감에서만 뺀다 — 초안 값은 그대로 두어, 열이 생기면 다시 쓸 수 있다."""
    unmapped = customers.unmapped_fields()
    cells = {"name": customers.name_of(proposal)}
    cells |= {
        k: str(v)
        for k in ("phone", "address")
        if k not in unmapped and (v := proposal.draft.get(k))
    }
    line = {"id": proposal.waiting_code, "new_only": True, "cells": cells}
    proposal.job = jobs.create(Job.Kind.WRITE, {"sheet": proposals.SHEET, "lines": [line]})
    proposal.save(update_fields=["job"])
    _redraw(proposal)


def _redraw(proposal: CustomerProposal) -> None:
    for message in customers.linked(proposal):
        card_changed(message)


# ── 도우미 결과·사본·시한 ────────────────────────────────────────────────────────────────


def follow(job: Job) -> None:
    """거래처 쓰기 일감의 결과를 그 일감을 든 제안에. 일감 행은 부른 쪽이 이미 잠갔다."""
    held = CustomerProposal.objects.filter(job=job).values_list("pk", flat=True).first()
    if held is None:
        return
    done = job.status == Job.Status.DONE
    if done:
        _lock_copy()
    proposal, result = proposals.apply(
        held,
        Event.JOB_DONE if done else Event.JOB_FAILED,
        job_id=job.pk,
        reason="" if done else _why(job),
    )
    if isinstance(result, Rejected):
        return
    _redraw(proposal)
    if done:
        _compare(proposal)


def _why(job: Job) -> str:
    """실패·불일치 결과의 멈춤 까닭."""
    result = job.result if isinstance(job.result, dict) else {}
    if result.get("exists"):
        return EXISTS
    if result.get("duplicate"):
        return TWO_ROWS
    if job.status == Job.Status.MISMATCH:
        return DIFFERS
    return str(result.get("error") or "")


@transaction.atomic
def on_copy() -> None:
    """거래처 사본을 받았다: 사본 대기 제안마다 대조한다."""
    _lock_copy()
    for proposal in CustomerProposal.objects.filter(state=State.AWAITING_COPY):
        _compare(proposal)


def _lock_copy() -> None:
    """사본 대기에 들어가는 일과 사본 대조를 한 줄로 세운다. 서로의 커밋 전 모습을 보고 둘 다
    지나치면, 다음 사본은 해시만 와서 다시 대조하지 않는다. 제안 행보다 먼저 잡는다."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT pg_advisory_xact_lock(hashtext(%s))", [f"proposals-copy:{current_tenant().pk}"]
        )


def _compare(proposal: CustomerProposal) -> None:
    """기다리는 코드를 지금 거래처 사본에서 찾는다: 한 줄이면 반영됨, 두 줄 이상이면 멈춤."""
    code = proposal.waiting_code
    found = SnapshotRow.objects.filter(snapshot__sheet=proposals.SHEET, key=code)
    rows = list(found.values_list("values", flat=True)[:2])
    if not rows:
        return
    event = Event.COPY_ONE if len(rows) == 1 else Event.COPY_MANY
    proposal, result = proposals.apply(proposal.pk, event, code=code)
    if isinstance(result, Rejected):
        return
    if result.state is State.APPLIED:
        customers.release(proposal, code, str(rows[0].get("name") or customers.name_of(proposal)))
    else:
        _redraw(proposal)


def expire() -> int:
    """시한이 지난 사본 대기 제안을 멈춘다(「장부에 안 보임」). 멈춘 수."""
    due = CustomerProposal.objects.filter(state=State.AWAITING_COPY, deadline__lte=now())
    stopped = 0
    for proposal_id in list(due.values_list("pk", flat=True)):
        with transaction.atomic():
            proposal, result = proposals.apply(proposal_id, Event.DEADLINE)
            if isinstance(result, Rejected):  # 그사이 사본에 보였거나 사람이 코드를 고쳤다
                continue
            _redraw(proposal)
            stopped += 1
    return stopped
