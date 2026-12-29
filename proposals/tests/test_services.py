"""전이 서비스: 원장, 잠금 겹침, 코드 중복, 일감·시한."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import pytest
from django.db import connection, transaction
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import NotFound
from sandcorp_kit.core.models import Tenant

from accounts import korean
from accounts.testing import Seat
from connector import jobs
from connector.models import Job, Snapshot, SnapshotRow
from intake.models import LedgerEntry, Message, Paste
from proposals import services
from proposals.models import CustomerProposal
from proposals.transitions import (
    EXISTS,
    NOT_SEEN,
    TWO_ROWS,
    Event,
    Move,
    Orders,
    Refusal,
    Rejected,
    State,
)

T0 = datetime(2026, 12, 11, 0, 0, tzinfo=UTC)
CONFIRM = ["intake.*"]
WRITE = ["intake.*", "ledger_customer.write"]


def _cases(n: int) -> list[Message]:
    paste = Paste.objects.create(text="새 손님 주문")
    return [Message.objects.create(paste=paste, position=i, text="주문") for i in range(n)]


def _new(name: str = "한빛상사") -> CustomerProposal:
    return services.propose(name_key=name, messages=[], draft={})


def _do(
    proposal: CustomerProposal, event: Event, *, code: str = "", reason: str = "", job_id: str = ""
) -> Move | Rejected:
    return services.apply(
        proposal.pk, event, scopes=WRITE, code=code, reason=reason, job_id=job_id
    )[1]


def _fresh(proposal: CustomerProposal) -> CustomerProposal:
    return CustomerProposal.objects.get(pk=proposal.pk)


def _writing(code: str = "C0042") -> tuple[CustomerProposal, Job]:
    """쓰는 중 제안과 그 일감(일감은 부르는 쪽이 만들어 넣는다)."""
    proposal = _new(code)
    assert _do(proposal, Event.WRITE, code=code) == Move(State.WRITING, Orders.WAITING)
    job = jobs.create(Job.Kind.WRITE, {})
    proposal = _fresh(proposal)
    proposal.job = job
    proposal.save(update_fields=["job"])
    return proposal, job


def _copy(*codes: str) -> None:
    snapshot = Snapshot.objects.create(sheet="customers", read_at=T0, digest="d")
    for i, code in enumerate(codes):
        SnapshotRow.objects.create(snapshot=snapshot, row=i + 2, key=code)


def test_proposal_and_each_transition_are_in_the_ledger(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    with with_tenant(a.tenant):
        cases = _cases(2)
        proposal = services.propose(name_key="한빛상사", messages=cases, phone="0100000000")
        services.apply(proposal.pk, Event.NEW, by=a.user, scopes=CONFIRM)
        services.apply(proposal.pk, Event.WRITE, by=a.user, scopes=WRITE, code=" C0042 ")

        proposal = _fresh(proposal)
        assert (proposal.state, proposal.waiting_code) == ("writing", "C0042")
        assert sorted(proposal.links.values_list("message_id", flat=True)) == sorted(
            c.pk for c in cases
        )
        made, judged, wrote = LedgerEntry.objects.order_by("at", "id")
        assert (made.action, made.data["proposal"]) == ("proposal_made", proposal.pk)
        assert (judged.action, judged.data["from"], judged.data["to"]) == (
            "proposal_moved",
            "proposed",
            "draft",
        )
        assert (wrote.data["event"], wrote.data["to"], wrote.data["code"]) == (
            "write",
            "writing",
            "C0042",
        )
        assert wrote.actor_id == a.user.pk


def test_refusal_changes_nothing(two_tenants: tuple[Seat, Seat]) -> None:
    a, b = two_tenants
    with with_tenant(a.tenant):
        proposal = _new()
        _, refused = services.apply(proposal.pk, Event.WRITE, scopes=CONFIRM, code="C0042")
        assert refused == Rejected(Refusal.FORBIDDEN, "권한 없음")
        assert _fresh(proposal).state == "proposed"
        _do(proposal, Event.WRITE, code="C0042")
        before = (_fresh(proposal).updated_at, LedgerEntry.objects.count())
        assert _do(proposal, Event.WRITE, code="C0042") == Rejected(Refusal.ALREADY, "이미 쓰는 중")
        assert (_fresh(proposal).updated_at, LedgerEntry.objects.count()) == before
    with with_tenant(b.tenant), pytest.raises(NotFound):
        _do(proposal, Event.DISCARD)


def test_code_must_be_new_except_when_a_person_put_it_in_the_ledger(
    two_tenants: tuple[Seat, Seat],
) -> None:
    a, b = two_tenants
    with with_tenant(b.tenant):  # 다른 테넌트의 코드는 상관없다
        _copy("C0100")
    with with_tenant(a.tenant):
        _copy("C0001", "C0002")
        first, second = _new("가"), _new("나")
        assert services.propose_code() == "C0003"
        assert _do(first, Event.WRITE, code="C0003") == Move(State.WRITING, Orders.WAITING)
        assert services.propose_code() == "C0004"  # 열린 제안의 코드도 센다
        second.draft = {"code": "C0007"}
        second.save(update_fields=["draft"])
        assert services.propose_code() == "C0008"  # 초안 코드도
        for taken in ("C0001", "C0003"):  # 사본, 열린 제안
            got = _do(second, Event.WRITE, code=taken)
            assert got == Rejected(
                Refusal.DUPLICATE_CODE, f"코드 {taken}{korean.eun(taken)} 이미 있습니다"
            )
        assert services.code_taken("C0001")
        assert not services.code_taken("C0003", first.pk)
        assert not services.code_taken("C0100")
        # 직접 넣음: 사본에 있는 코드는 되고, 다른 열린 제안의 코드는 안 된다.
        stopped, job = _writing("C0009")
        _do(stopped, Event.JOB_FAILED, job_id=job.pk, reason=EXISTS)
        resend = _do(stopped, Event.RESEND)
        assert isinstance(resend, Rejected) and resend.refusal is Refusal.USE_MANUAL
        manual = _do(stopped, Event.MANUAL, code="C0003")
        assert isinstance(manual, Rejected) and manual.refusal is Refusal.DUPLICATE_CODE
        assert _do(stopped, Event.MANUAL, code="C0002") == Move(State.AWAITING_COPY, Orders.HELD)
        # 코드 고치기도 같다.
        fixed = _do(stopped, Event.FIX_CODE, code="C0003")
        assert isinstance(fixed, Rejected) and fixed.refusal is Refusal.DUPLICATE_CODE
        assert _do(stopped, Event.FIX_CODE, code="C0001") == Move(State.AWAITING_COPY, Orders.HELD)
        # 끝난 제안의 코드는 풀린다.
        _do(first, Event.DISCARD)
        assert not services.code_taken("C0003")


def test_job_result_copy_and_deadline(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    with with_tenant(a.tenant), use_clock(FixedClock(T0)):
        proposal, job = _writing()
        stale = _do(proposal, Event.JOB_DONE, job_id="other")
        assert isinstance(stale, Rejected) and stale.refusal is Refusal.STALE
        _do(proposal, Event.JOB_DONE, job_id=job.pk)
        assert _fresh(proposal).deadline == T0 + timedelta(minutes=10)
        early = _do(proposal, Event.DEADLINE)
        assert isinstance(early, Rejected) and early.refusal is Refusal.STALE
    with with_tenant(a.tenant), use_clock(FixedClock(T0 + timedelta(minutes=10))):
        _do(proposal, Event.DEADLINE)
        got = _fresh(proposal)
        assert (got.state, got.stop_reason, got.deadline) == ("stopped", NOT_SEEN, None)
        # 다시 보내기: 옛 일감을 놓는다 — 그 일감의 늦은 보고는 받지 않는다.
        assert _do(proposal, Event.RESEND) == Move(State.WRITING, Orders.HELD)
        assert (_fresh(proposal).job, _fresh(proposal).stop_reason) == (None, "")
        late = _do(proposal, Event.JOB_FAILED, job_id=job.pk)
        assert isinstance(late, Rejected) and late.refusal is Refusal.STALE


def test_waiting_for_the_copy(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    week = T0 + timedelta(days=7)
    with with_tenant(a.tenant), use_clock(FixedClock(T0)):
        proposal = _new()
        _do(proposal, Event.NEW)
        _do(proposal, Event.REGISTER_LATER, code="C0042")
        assert _fresh(proposal).deadline == week
    later = T0 + timedelta(days=1)
    with with_tenant(a.tenant), use_clock(FixedClock(later)):
        _do(proposal, Event.FIX_CODE, code="C0043")  # 그때부터 다시 7일
        assert _fresh(proposal).deadline == later + timedelta(days=7)
        old = _do(proposal, Event.COPY_ONE, code="C0042")
        assert isinstance(old, Rejected) and old.refusal is Refusal.STALE
        _do(proposal, Event.COPY_MANY, code="C0043")
        assert _fresh(proposal).stop_reason == TWO_ROWS
        _do(proposal, Event.MANUAL, code="C0044")
        assert _do(proposal, Event.COPY_ONE, code="C0044") == Move(State.APPLIED, Orders.WRITE)
        got = _fresh(proposal)
        assert (got.state, got.waiting_code, got.deadline) == ("applied", "C0044", None)


def test_discard_closes_a_waiting_job_but_not_one_being_written(
    two_tenants: tuple[Seat, Seat],
) -> None:
    a, _ = two_tenants
    with with_tenant(a.tenant):
        waiting, open_job = _writing("C0001")
        assert _do(waiting, Event.DISCARD) == Move(State.DISCARDED, Orders.DROPPED)
        assert Job.objects.get(pk=open_job.pk).status == "closed"

        writing, job = _writing("C0002")
        [claimed] = jobs.claim()
        jobs.begin(job.pk, claimed.attempts)
        got = _do(writing, Event.DISCARD)
        assert isinstance(got, Rejected) and got.refusal is Refusal.JOB_WRITING
        assert (_fresh(writing).state, Job.objects.get(pk=job.pk).status) == ("writing", "writing")


# ── 잠금 겹침 ───────────────────────────────────────────────────────────────────────────────


def _blocked_by_me(deadline: float = 3.0) -> bool:
    """다른 연결이 이 연결의 잠금을 기다리기 시작하는 사건을 기다린다."""
    end = time.monotonic() + deadline
    with connection.cursor() as c:
        while time.monotonic() < end:
            c.execute(
                "SELECT EXISTS (SELECT 1 FROM pg_locks WHERE NOT granted"
                " AND pg_backend_pid() = ANY(pg_blocking_pids(pid)))"
            )
            if c.fetchone()[0]:
                return True
    return False


def _overlap(
    tenant: Tenant, first: Callable[[], object], second: Callable[[], Move | Rejected]
) -> Move | Rejected:
    """`first` 가 커밋하기 전에 다른 연결의 `second` 가 그 잠금에 걸리게 한 뒤 둘 다 끝낸다."""
    results: list[Move | Rejected] = []

    def run() -> None:
        try:
            with with_tenant(tenant):
                results.append(second())
        finally:
            connection.close()

    other = threading.Thread(target=run)
    with with_tenant(tenant), transaction.atomic():
        first()
        other.start()
        waited = _blocked_by_me()
    other.join(timeout=5)
    assert waited
    return results[0]


@pytest.mark.django_db(transaction=True)
def test_two_people_writing_at_once_make_one_write(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    with with_tenant(a.tenant):
        proposal = _new()

    def write() -> Move | Rejected:
        return _do(proposal, Event.WRITE, code="C0042")

    late = _overlap(a.tenant, write, write)
    assert late == Rejected(Refusal.ALREADY, "이미 쓰는 중")
    with with_tenant(a.tenant):
        assert LedgerEntry.objects.filter(action="proposal_moved").count() == 1


@pytest.mark.django_db(transaction=True)
def test_two_proposals_taking_one_code_at_once(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    with with_tenant(a.tenant):
        first, second = _new("가"), _new("나")

    late = _overlap(
        a.tenant,
        lambda: _do(first, Event.WRITE, code="C0042"),
        lambda: _do(second, Event.WRITE, code="C0042"),
    )
    assert late == Rejected(Refusal.DUPLICATE_CODE, "코드 C0042는 이미 있습니다")
    with with_tenant(a.tenant):
        assert (_fresh(second).state, _fresh(second).waiting_code) == ("proposed", "")


@pytest.mark.django_db(transaction=True)
def test_discard_does_not_wait_for_a_job_the_helper_is_reporting(
    two_tenants: tuple[Seat, Seat],
) -> None:
    """도우미 보고는 일감 → 제안 순서로 잠근다 — 버리기가 일감 잠금을 기다리면 교착이다."""
    a, _ = two_tenants
    with with_tenant(a.tenant):
        proposal, job = _writing()
    results: list[Move | Rejected] = []

    def discard() -> None:
        try:
            with with_tenant(a.tenant):
                results.append(_do(proposal, Event.DISCARD))
        finally:
            connection.close()

    other = threading.Thread(target=discard)
    with with_tenant(a.tenant), transaction.atomic():
        Job.objects.select_for_update().get(pk=job.pk)
        other.start()
        other.join(timeout=3)
        assert not other.is_alive()
    [got] = results
    assert isinstance(got, Rejected) and got.refusal is Refusal.JOB_WRITING
