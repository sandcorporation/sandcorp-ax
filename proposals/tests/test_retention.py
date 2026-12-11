"""보관 기한(명세 #215 정한 것 5): 새 거래처 제안은 끝난 지 90일이 지나면 전화·주소·근거를 비운다.
열린 제안과 끝난 지 90일 안 된 것은 그대로. 거래처 쓰기 일감에 실린 전화·주소도 같다."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant

from accounts.testing import Seat
from connector import jobs
from connector.models import Job
from intake.models import LedgerEntry
from intake.tests.test_mail_in import T0
from intake.tests.test_retention import _run
from proposals import services
from proposals.models import CustomerProposal
from proposals.tests.test_services import WRITE
from proposals.transitions import OPEN, TERMINAL, Event, State

DAY = timedelta(days=1)
PHONE = "010-0000-9999"
ADDRESS = "솔내읍 1길 2"


def _proposal(name: str, state: State, day: int = 0) -> CustomerProposal:
    """T0 에서 `day` 일 뒤에 만들어져 지금 `state` 인 제안."""
    candidate = {
        "code": "C007",
        "name": "선우길",
        "village": "솔내읍",
        "reasons": [f"전화 {PHONE} 이 C007 와 같음"],
    }
    with use_clock(FixedClock(T0 + day * DAY)):
        proposal = services.propose(
            name_key=name,
            messages=[],
            phone="01000009999",
            candidates=[candidate],
            evidence=[f"「{ADDRESS} 로 보내 주세요, {PHONE}」"],
            draft={"name": name, "code": "C100", "phone": PHONE, "address": ADDRESS},
        )
    CustomerProposal.objects.filter(pk=proposal.pk).update(state=state)
    return proposal


def _job(status: str, proposal: CustomerProposal | None = None, ended: int = 0) -> Job:
    """T0 에 만들어 `ended` 일 뒤에 끝난 거래처 쓰기 일감. `proposal` 이 있으면 그 제안이 든다."""
    cells = {"name": "들녘농원", "phone": PHONE, "address": ADDRESS}
    line = {"id": "C100", "new_only": True, "cells": cells}
    with use_clock(FixedClock(T0)):
        job = jobs.create(Job.Kind.WRITE, {"sheet": "customers", "lines": [line]})
    Job.objects.filter(pk=job.pk).update(status=status, done_at=T0 + ended * DAY)
    if proposal:
        CustomerProposal.objects.filter(pk=proposal.pk).update(job=job)
    return job


def _kept(proposal: CustomerProposal) -> bool:
    got = CustomerProposal.objects.get(pk=proposal.pk)
    held = (got.phone, got.draft.get("phone"), got.draft.get("address"))
    return held == ("01000009999", PHONE, ADDRESS) and bool(got.evidence)


def _cells(job: Job) -> dict[str, str]:
    cells: dict[str, str] = Job.objects.get(pk=job.pk).payload["lines"][0]["cells"]
    return cells


def test_old_finished_proposals_lose_phone_address_and_evidence(
    two_tenants: tuple[Seat, Seat],
) -> None:
    a, b = two_tenants
    with with_tenant(a.tenant):
        done = [_proposal(f"끝-{s}", s) for s in sorted(TERMINAL)]
        still_open = [_proposal(f"열림-{s}", s) for s in OPEN]
        recent = _proposal("최근", State.DISCARDED, day=30)
        applied = next(p for p in done if p.name_key == "끝-applied")
        written, resent = _job(Job.Status.DONE, applied), _job(Job.Status.FAILED)
        stopped = next(p for p in still_open if p.name_key == "열림-stopped")
        held = _job(Job.Status.FAILED, stopped)
    with with_tenant(b.tenant):
        theirs = _proposal("남의 손님", State.MATCHED)

    assert _run(a, T0 + 89 * DAY)["proposals"] == 0
    with with_tenant(a.tenant):
        assert all(_kept(p) for p in [*done, *still_open, recent])
        assert _cells(written)["phone"] == PHONE

    assert _run(a, T0 + 91 * DAY)["proposals"] == len(done)
    with with_tenant(a.tenant):
        for p in done:
            got = CustomerProposal.objects.get(pk=p.pk)
            assert (got.phone, got.evidence) == ("", [])
            assert got.draft == {"name": p.name_key, "code": "C100"}
            assert [(c["code"], c["reasons"]) for c in got.candidates] == [("C007", [])]
        assert all(_kept(p) for p in [*still_open, recent])
        # 끝난 일감(제안이 든 것, 다시 보내기로 놓은 것)은 이름만 남고, 열린 제안의 일감은 그대로.
        assert _cells(written) == _cells(resent) == {"name": "들녘농원"}
        assert _cells(held)["phone"] == PHONE
        history = str(list(LedgerEntry.objects.values_list("data", flat=True)))
        assert PHONE not in history and ADDRESS not in history
    with with_tenant(b.tenant):
        got = CustomerProposal.objects.get(pk=theirs.pk)
        assert (got.phone, got.evidence, "phone" in got.draft) == ("", [], False)

    assert _run(a, T0 + 92 * DAY)["proposals"] == 0


def _apply(proposal: CustomerProposal, day: int, event: Event, **given: Any) -> None:
    with use_clock(FixedClock(T0 + day * DAY)):
        services.apply(proposal.pk, event, scopes=WRITE, **given)


def test_period_starts_when_the_proposal_ends_not_when_it_is_made(
    two_tenants: tuple[Seat, Seat],
) -> None:
    """D0 에 만들어 장부에 쓰고, 사본 대기로 있다가 D95 에 반영됐다."""
    a, _ = two_tenants
    with with_tenant(a.tenant):
        proposal = _proposal("들녘농원", State.PROPOSED)
        _apply(proposal, 0, Event.WRITE, code="C100")
        written = _job(Job.Status.DONE, proposal)
        _apply(proposal, 0, Event.JOB_DONE, job_id=written.pk)
        _apply(proposal, 95, Event.COPY_ONE, code="C100")
        assert CustomerProposal.objects.get(pk=proposal.pk).state == State.APPLIED

    assert _run(a, T0 + 96 * DAY)["proposals"] == 0
    with with_tenant(a.tenant):
        assert _kept(proposal) and _cells(written)["phone"] == PHONE

    assert _run(a, T0 + (95 + 91) * DAY)["proposals"] == 1
    with with_tenant(a.tenant):
        assert not _kept(proposal) and _cells(written) == {"name": "들녘농원"}


def test_job_no_proposal_holds_is_kept_for_the_period_after_it_ends(
    two_tenants: tuple[Seat, Seat],
) -> None:
    a, _ = two_tenants
    with with_tenant(a.tenant):
        dropped = _job(Job.Status.FAILED, ended=50)  # D0 에 만들어 D50 에 실패

    _run(a, T0 + 91 * DAY)
    with with_tenant(a.tenant):
        assert _cells(dropped)["phone"] == PHONE

    _run(a, T0 + 141 * DAY)
    with with_tenant(a.tenant):
        assert _cells(dropped) == {"name": "들녘농원"}
