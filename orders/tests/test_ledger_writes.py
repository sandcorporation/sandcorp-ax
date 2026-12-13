"""거래처 장부 쓰기: 일감 → 도우미 결과 → 사본 대조 → 주문 쓰기, 멈춤과 시한."""

from __future__ import annotations

import ast
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from itertools import count
from typing import Any

import pytest
from django.db import connection
from django.test import override_settings
from sandcorp_kit.core.clock import FixedClock, now, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import InvalidArgs
from sandcorp_kit.jobs import registry, runner
from sandcorp_kit.jobs.models import JobRun

from accounts.testing import Seat, seat
from axhelper.excel import FakeExcel, SheetMap
from axhelper.loop import Helper as HelperLoop
from connector import api, jobs
from connector.fake_helper import LocalServer
from connector.models import Helper, Job
from connector.testing import bind
from orders import ledger_writes
from orders.tests.test_customers import (
    _codes,
    _confirm,
    _fresh,
    _load,
    _page,
    _proposal,
    _step,
    _two,
    _writes,
)
from proposals.models import CustomerProposal
from proposals.tests.test_services import WRITE, _overlap
from proposals.transitions import EXISTS, NOT_SEEN, TWO_ROWS, Rejected

pytestmark = pytest.mark.usefixtures("recorded_drafts")

CUSTOMERS = SheetMap(tab="거래처", id_col="A", columns={"name": "B", "phone": "C", "address": "D"})
NEW_ROW = {"name": "들녘농원", "code": "C100", "phone": "010-0000-9999"}
T0 = datetime(2030, 1, 1, tzinfo=UTC)  # 일감이 만들어진 시각보다 뒤
_digest = count()


def _ready(who: Seat) -> None:
    """참조 데이터, 거래처 맞춤, 붙은 도우미."""
    _load(who)
    bind(who.tenant, {"customers": CUSTOMERS})
    with with_tenant(who.tenant):
        Helper.objects.create(client_id="helper", seen_at=now())


def _drafted(who: Seat) -> tuple[Any, Any]:
    """같은 새 손님의 주문 둘, 첫 건은 거래처를 기다리며 확인해 뒀다."""
    _ready(who)
    first, second = _two(who)
    assert _step(who, first, "new").status_code == 303
    assert _confirm(who, first).status_code == 303
    return first, second


def _customer_jobs(who: Seat) -> list[Job]:
    with with_tenant(who.tenant):
        return list(Job.objects.filter(payload__sheet="customers").order_by("created_at", "id"))


def _report(who: Seat, outcome: str, result: dict[str, Any] | None = None) -> None:
    """도우미가 대기 일감 하나를 집어 쓰기 직전 확인 뒤 결과를 보고한다."""
    with with_tenant(who.tenant):
        [job] = api.do_claim({})["jobs"]
        api.do_begin(job["id"], {"attempt": job["attempt"]})
        api.do_result(
            job["id"], {"attempt": job["attempt"], "outcome": outcome, "result": result or {}}
        )


def _copy(who: Seat, *codes: str) -> None:
    """거래처 사본: 기존 거래처 하나와 `codes` 줄들."""
    rows = [("C007", "선우길"), *((code, "들녘농원") for code in codes)]
    body = [{"row": n + 2, "id": c, "values": {"name": name}} for n, (c, name) in enumerate(rows)]
    with with_tenant(who.tenant):
        api.do_snapshot("customers", {"digest": f"d{next(_digest)}", "rows": body})


def _now_at(who: Seat) -> tuple[str, str]:
    proposal = _proposal(who)
    return proposal.state, proposal.stop_reason


def _act(who: Seat, act: Any, *args: str) -> Rejected | None:
    with with_tenant(who.tenant):
        result: Rejected | None = act(_proposal(who).pk, *args, by=who.user, scopes=WRITE)
        return result


def test_orders_are_written_only_after_one_customer_row_is_in_the_copy(
    two_tenants: tuple[Seat, Seat],
) -> None:
    a, _ = two_tenants
    first, second = _drafted(a)

    assert _step(a, first, "write", **NEW_ROW).status_code == 303
    [job] = _customer_jobs(a)
    assert job.payload["lines"] == [
        {
            "id": "C100",
            "new_only": True,
            "cells": {"name": "들녘농원", "phone": "010-0000-9999"},
        }
    ]
    assert job.payload["map"]["tab"] == "거래처"
    assert _now_at(a) == ("writing", "") and _proposal(a).job_id == job.pk
    assert _writes(a, first) == 0
    # 남이 늦게 누르면 일감은 늘지 않고 앞의 결과를 알림으로 받는다(같은 사람은 #395).
    other = seat(a.tenant.slug, email="second@example.test")
    assert _step(other, first, "write", **NEW_ROW).status_code == 303
    assert "이미 쓰는 중" in _page(other, first)
    assert len(_customer_jobs(a)) == 1

    _report(a, "done")
    assert _now_at(a) == ("awaiting_copy", "") and _writes(a, first) == 0
    _copy(a)  # 아직 안 보인다
    assert _now_at(a) == ("awaiting_copy", "") and _writes(a, first) == 0
    _copy(a, "C100")
    assert _now_at(a) == ("applied", "")
    assert _codes(a, first) == ["C100"] and _writes(a, first) == 1
    assert _fresh(a, second).draft["customer"]["code"] == "C100"
    assert _writes(a, second) == 0  # 아직 확인 전


@pytest.mark.parametrize("mapped", [True, False], ids=["열 있음", "열 없음"])
def test_phone_and_address_are_taken_only_when_the_ledger_has_their_columns(
    two_tenants: tuple[Seat, Seat], mapped: bool
) -> None:
    a, _ = two_tenants
    _load(a)
    columns = CUSTOMERS.columns if mapped else {"name": "B"}
    bind(a.tenant, {"customers": SheetMap(tab="거래처", id_col="A", columns=columns)})
    with with_tenant(a.tenant):
        Helper.objects.create(client_id="helper", seen_at=now())
    first, _second = _two(a)
    assert _step(a, first, "new").status_code == 303

    page = _page(a, first)
    for field, label in (("phone", "전화"), ("address", "주소")):
        assert (f'id="cust-{field}"' in page) is mapped
        assert (f"장부에 {label} 열 없음 · 쓰지 않음" in page) is not mapped

    # 칸이 없는데 값이 와도 받지 않는다.
    assert _step(a, first, "write", **NEW_ROW, address="솔내읍 들판길 12").status_code == 303
    sent = {"phone": "010-0000-9999", "address": "솔내읍 들판길 12"} if mapped else {}
    [job] = _customer_jobs(a)
    assert job.payload["lines"][0]["cells"] == {"name": "들녘농원", **sent}
    draft = _proposal(a).draft
    assert {k: draft[k] for k in ("phone", "address") if draft.get(k)} == sent


@pytest.mark.parametrize("step", ["write", "later"])
def test_columns_the_ledger_lacks_keep_their_draft_values(
    two_tenants: tuple[Seat, Seat], step: str
) -> None:
    a, _ = two_tenants
    _load(a)
    bind(a.tenant, {"customers": SheetMap(tab="거래처", id_col="A", columns={"name": "B"})})
    with with_tenant(a.tenant):
        Helper.objects.create(client_id="helper", seen_at=now())
    first, _second = _two(a)
    assert _step(a, first, "new").status_code == 303
    with with_tenant(a.tenant):
        p = CustomerProposal.objects.get()
        p.draft = {**p.draft, "phone": "010-0000-9999", "address": "솔내읍 들판길 12"}
        p.save(update_fields=["draft"])
    assert _step(a, first, step, name="들녘농원", code="C100").status_code == 303
    draft = _proposal(a).draft
    assert (draft["phone"], draft["address"]) == ("010-0000-9999", "솔내읍 들판길 12")
    for job in _customer_jobs(a):
        assert job.payload["lines"][0]["cells"] == {"name": "들녘농원"}


def test_two_rows_with_the_code_stop_and_manual_entry_applies_at_once(
    two_tenants: tuple[Seat, Seat],
) -> None:
    a, _ = two_tenants
    first, _second = _drafted(a)
    _step(a, first, "write", **NEW_ROW)
    _report(a, "done")
    _copy(a, "C100", "C100")
    assert _now_at(a) == ("stopped", TWO_ROWS) and _writes(a, first) == 0
    refused = _act(a, ledger_writes.resend)
    assert refused is not None and "직접 넣음" in refused.reason
    assert len(_customer_jobs(a)) == 1

    _copy(a, "C100")  # 한 줄을 지웠다 — 멈춘 제안은 사람이 넘긴다
    assert _now_at(a) == ("stopped", TWO_ROWS)
    assert _act(a, ledger_writes.manual, "C100") is None
    assert _now_at(a) == ("applied", "") and _writes(a, first) == 1


def test_copy_that_arrived_before_the_result_is_seen_when_the_job_ends(
    two_tenants: tuple[Seat, Seat],
) -> None:
    """해시만 오는 다음 사본은 대조를 부르지 않는다 — 사본 대기에 들어갈 때 한 번 본다."""
    a, _ = two_tenants
    first, _second = _drafted(a)
    _step(a, first, "write", **NEW_ROW)
    _copy(a, "C100")
    assert _now_at(a) == ("writing", "")
    _report(a, "done")
    assert _now_at(a) == ("applied", "") and _writes(a, first) == 1


def test_failed_write_is_sent_again(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    first, _second = _drafted(a)
    _step(a, first, "write", **NEW_ROW)
    _report(a, "failed", {"error": "저장 실패: 디스크"})
    assert _now_at(a) == ("stopped", "저장 실패: 디스크") and _writes(a, first) == 0
    assert _act(a, ledger_writes.resend) is None
    old, again = _customer_jobs(a)
    assert again.payload["lines"] == old.payload["lines"]
    assert _proposal(a).job_id == again.pk
    _report(a, "done")
    _copy(a, "C100")
    assert _now_at(a) == ("applied", "") and _writes(a, first) == 1


@pytest.fixture
def fake_helper_on() -> Iterator[None]:
    with override_settings(AX_FAKE_HELPER=True):
        yield


def _loop(who: Seat, *rows: tuple[str, str]) -> tuple[HelperLoop, FakeExcel]:
    lines = {1: {"A": "id", "B": "거래처"}}
    lines |= {n + 2: {"A": code, "B": name} for n, (code, name) in enumerate(rows)}
    book = FakeExcel({"거래처": lines})
    return HelperLoop(LocalServer(who.tenant), book, {}), book


@pytest.mark.usefixtures("fake_helper_on")
def test_helper_adds_the_customer_row_and_the_order_follows(
    two_tenants: tuple[Seat, Seat],
) -> None:
    a, _ = two_tenants
    first, _second = _drafted(a)
    _step(a, first, "write", **NEW_ROW)
    helper, book = _loop(a, ("C007", "선우길"))
    helper.tick()
    assert book.saved["거래처"][3] == {"A": "C100", "B": "들녘농원", "C": "010-0000-9999"}
    assert _now_at(a) == ("applied", "") and _writes(a, first) == 1


@pytest.mark.usefixtures("fake_helper_on")
def test_helper_leaves_a_row_that_already_has_the_code(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    first, _second = _drafted(a)
    _step(a, first, "write", **NEW_ROW)
    helper, book = _loop(a, ("C100", "남의 거래처"))  # 서버 사본에는 아직 없던 줄
    helper.tick()
    assert book.book["거래처"][2] == {"A": "C100", "B": "남의 거래처"}
    assert _now_at(a) == ("stopped", EXISTS) and _writes(a, first) == 0


def _tick_deadline(who: Seat, at: datetime) -> int:
    with use_clock(FixedClock(at)):
        root = runner.run_now("model.proposal_deadline", "test")
    assert root.status == "ok", root.error
    child = JobRun.objects.get(parent=root, tenant=who.tenant)
    return int(ast.literal_eval(child.output)["stopped"])


def test_deadline_stops_a_customer_that_never_shows_up(two_tenants: tuple[Seat, Seat]) -> None:
    job = registry.get("model.proposal_deadline")
    assert job is not None and (job.scope, job.cron_text) == ("tenant", "*/5 * * * *")
    a, _ = two_tenants
    first, _second = _drafted(a)
    _step(a, first, "write", **NEW_ROW)
    with use_clock(FixedClock(T0)):  # 집기·보고도 당긴 시각에
        _report(a, "done")
    assert _tick_deadline(a, T0 + timedelta(minutes=9)) == 0
    assert _tick_deadline(a, T0 + timedelta(minutes=10)) == 1
    assert _now_at(a) == ("stopped", NOT_SEEN) and _writes(a, first) == 0

    # 직접 넣음: 그때부터 7일.
    with use_clock(FixedClock(T0)):
        assert _act(a, ledger_writes.manual, "C100") is None
    assert _proposal(a).deadline == T0 + timedelta(days=7)
    assert _tick_deadline(a, T0 + timedelta(days=6)) == 0
    with use_clock(FixedClock(T0 + timedelta(days=6))):
        assert _act(a, ledger_writes.fix_code, "C101") is None
    assert _tick_deadline(a, T0 + timedelta(days=8)) == 0
    assert _tick_deadline(a, T0 + timedelta(days=13)) == 1


def test_fixing_to_a_code_already_in_the_copy_applies_at_once(
    two_tenants: tuple[Seat, Seat],
) -> None:
    """C100 을 기다린다고 적고 실제 장부에는 C101 로 넣었다."""
    a, _ = two_tenants
    first, second = _drafted(a)
    assert _step(a, first, "later", **NEW_ROW).status_code == 303
    _copy(a, "C101")
    assert _now_at(a) == ("awaiting_copy", "") and _writes(a, first) == 0

    assert _act(a, ledger_writes.fix_code, "C101") is None
    assert _now_at(a) == ("applied", "")
    assert _codes(a, first) == ["C101"] and _writes(a, first) == 1
    assert _fresh(a, second).draft["customer"]["code"] == "C101"


def test_fixing_to_a_code_with_two_rows_in_the_copy_stops(
    two_tenants: tuple[Seat, Seat],
) -> None:
    a, _ = two_tenants
    first, _second = _drafted(a)
    assert _step(a, first, "later", **NEW_ROW).status_code == 303
    _copy(a, "C101", "C101")
    assert _now_at(a) == ("awaiting_copy", "")

    assert _act(a, ledger_writes.fix_code, "C101") is None
    assert _now_at(a) == ("stopped", TWO_ROWS)
    assert _writes(a, first) == 0


def test_new_rows_go_only_to_the_order_ledger_and_customers(
    two_tenants: tuple[Seat, Seat],
) -> None:
    a, _ = two_tenants
    row = {"id": "F99", "cells": {"name": "새 품목"}}
    with with_tenant(a.tenant):
        with pytest.raises(InvalidArgs):
            jobs.create(Job.Kind.WRITE, {"sheet": "products", "lines": [row]})
        assert not Job.objects.exists()
        jobs.create(Job.Kind.WRITE, {"sheet": "products", "update_only": True, "lines": [row]})
        for sheet in ("orders", "customers"):
            jobs.create(Job.Kind.WRITE, {"sheet": sheet, "lines": [row]})


@pytest.mark.django_db(transaction=True)
def test_two_writers_at_once_make_one_job(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    _drafted(a)
    proposal = _proposal(a)
    connection.close()

    def write() -> Rejected | None:
        return ledger_writes.write(proposal.pk, NEW_ROW, by=a.user, scopes=WRITE)

    late = _overlap(a.tenant, write, write)  # type: ignore[arg-type]
    assert isinstance(late, Rejected) and late.reason == "이미 쓰는 중"
    assert len(_customer_jobs(a)) == 1
