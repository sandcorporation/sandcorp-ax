"""파일로 시작한 테넌트의 쓰기 일감: 도우미가 쓸 수 있는 맞춤이 생길 때까지 내주지 않는다."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from django.test import override_settings
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant

from accounts.testing import Seat
from axhelper.excel import FakeExcel
from axhelper.loop import Helper
from connector import jobs, mapping
from connector.fake_helper import LocalServer
from connector.models import Job, SheetBinding
from intake.tests.test_ledger_copy import (
    FARM_BOOK,
    FARM_MAP,
    OFFICE_BOOK,
    OFFICE_MAP,
    T0,
    Choices,
    confirm,
    csv_of,
    filed,
)
from intake.tests.test_ledger_upload import URL, send
from orders.tests.test_export import _order

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.usefixtures("recorded_drafts")]

COLUMNS = FARM_MAP["주문"][2]
NO_ID: Choices = FARM_MAP | {"주문": ("orders", "", COLUMNS)}
RECHECK = "다시 확인"


def _claim(who: Seat) -> list[Job]:
    with with_tenant(who.tenant), use_clock(FixedClock(T0 + timedelta(hours=1))):
        return jobs.claim()


def _helper_maps(who: Seat) -> set[str]:
    with with_tenant(who.tenant):
        return set(mapping.helper_sheets())


def _workbook(book: dict[str, list[list[Any]]]) -> FakeExcel:
    """도우미 쪽 엑셀: 올린 파일과 같은 탭·줄."""
    return FakeExcel(
        {
            tab: {
                n: {mapping.column_letter(i): v for i, v in enumerate(row) if v is not None}
                for n, row in enumerate(rows, 1)
            }
            for tab, rows in book.items()
        }
    )


def _tick(who: Seat, helper: Helper, at: timedelta) -> int:
    with override_settings(AX_FAKE_HELPER=True), use_clock(FixedClock(T0 + at)):
        return helper.tick()


def _reread_and_confirm(who: Seat, helper: Helper, choices: Choices) -> None:
    with use_clock(FixedClock(T0 + timedelta(hours=1))):
        assert who.client.post(who.url(URL), {"action": "reread"}).status_code == 302
    _tick(who, helper, timedelta(hours=1))
    with use_clock(FixedClock(T0 + timedelta(hours=1, minutes=1))):
        assert confirm(who, choices).status_code == 302


def test_mapping_without_an_id_column_is_held_until_confirmed_with_the_helper() -> None:
    admin = filed(FARM_BOOK, NO_ID)
    ref = _order(admin, "[박말순] [오전 9:00] 고토 6포")
    assert _helper_maps(admin) == {"customers", "products"}
    assert _claim(admin) == []

    excel = _workbook(FARM_BOOK)
    with override_settings(AX_FAKE_HELPER=True):
        helper = Helper(LocalServer(admin.tenant), excel, {})
    assert _tick(admin, helper, timedelta(minutes=30)) == 0  # 예외 없이 보류
    assert set(helper.mapped) == {"customers", "products"}
    before = helper.map_version
    page = admin.client.get(admin.url(URL)).content.decode()
    assert RECHECK in page

    _reread_and_confirm(admin, helper, FARM_MAP)
    assert RECHECK not in admin.client.get(admin.url(URL)).content.decode()
    with with_tenant(admin.tenant):
        assert mapping.version() != before

    assert _tick(admin, helper, timedelta(hours=2)) == 1
    written = [row for row in excel.saved["주문"].values() if row.get("A") == ref]
    assert [(row["E"], row["C"]) for row in written] == [("6", "C1")]


def test_an_unmapped_order_sheet_keeps_the_warning_and_says_why() -> None:
    without = {k: v for k, v in FARM_MAP.items() if k != "주문"}
    admin = filed(FARM_BOOK, without)
    ref = _order(admin, "[박말순] [오전 9:00] 고토 6포")
    excel = _workbook(FARM_BOOK)
    with override_settings(AX_FAKE_HELPER=True):
        helper = Helper(LocalServer(admin.tenant), excel, {})
    _tick(admin, helper, timedelta(minutes=30))
    _reread_and_confirm(admin, helper, without)

    page = admin.client.get(admin.url(URL)).content.decode()
    assert f"{RECHECK}</strong> · 주문 —" in page
    assert (
        "「주문」 탭 맞춤이 필요합니다" in admin.client.get(admin.url("writes/")).content.decode()
    )

    _reread_and_confirm(admin, helper, FARM_MAP)
    assert RECHECK not in admin.client.get(admin.url(URL)).content.decode()
    assert "맞춤이 필요합니다" not in admin.client.get(admin.url("writes/")).content.decode()
    assert _tick(admin, helper, timedelta(hours=2)) == 1
    assert ref in {row.get("A") for row in excel.saved["주문"].values()}


def test_csv_mapping_is_held_even_with_an_id_column() -> None:
    admin = filed(FARM_BOOK, {k: v for k, v in FARM_MAP.items() if k != "주문"})
    rows = FARM_BOOK["주문"][0], ["XL1", "2026-04-13", "C1", "F03", "4", "포", "2026-04-15"]
    assert send(admin, "주문.csv", csv_of(*(",".join(r) for r in rows))).status_code == 302
    assert confirm(admin, FARM_MAP).status_code == 302
    _order(admin, "[박말순] [오전 9:00] 고토 6포")
    assert _helper_maps(admin) == {"customers", "products"}
    assert _claim(admin) == []

    with override_settings(AX_FAKE_HELPER=True):
        helper = Helper(LocalServer(admin.tenant), _workbook(FARM_BOOK), {})
    _tick(admin, helper, timedelta(minutes=30))
    _reread_and_confirm(admin, helper, FARM_MAP)

    [job] = _claim(admin)
    with with_tenant(admin.tenant):
        assert job.payload["map"] == mapping.helper_sheets()["orders"]
        assert SheetBinding.objects.get(kind="orders").from_csv is False


def test_a_job_with_an_old_map_is_given_with_the_current_one() -> None:
    admin = filed(FARM_BOOK, FARM_MAP)
    _order(admin, "[박말순] [오전 9:00] 고토 6포")
    moved = {k: v for k, v in COLUMNS.items() if k != "G"} | {"H": "delivery_date"}
    with with_tenant(admin.tenant):
        [job] = Job.objects.filter(kind=Job.Kind.WRITE)
        job.payload = {**job.payload, "map": {**job.payload["map"], "columns": moved}}
        job.save(update_fields=["payload"])

    [given] = _claim(admin)
    with with_tenant(admin.tenant):
        assert given.payload["map"] == mapping.helper_sheets()["orders"]


def test_reconfirmed_map_reaches_every_waiting_job_beyond_one_batch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(jobs, "BATCH", 2)
    swapped = COLUMNS | {"B": "delivery_date", "G": "received_at"}
    admin = filed(FARM_BOOK, FARM_MAP | {"주문": ("orders", "A", swapped)})
    refs = [_order(admin, f"[박말순] [오전 9:0{n}] 고토 {n + 5}포", n) for n in range(4)]
    with use_clock(FixedClock(T0 + timedelta(minutes=10))):
        assert confirm(admin, FARM_MAP).status_code == 302

    excel = _workbook(FARM_BOOK)
    with override_settings(AX_FAKE_HELPER=True):
        helper = Helper(LocalServer(admin.tenant), excel, {})
    assert [_tick(admin, helper, timedelta(hours=1, minutes=n)) for n in (0, 1)] == [2, 2]
    rows = {row["A"]: (row["B"], row["G"]) for row in excel.saved["주문"].values() if "A" in row}
    assert len({rows[ref] for ref in refs}) == 1, rows  # 앞 묶음과 뒤 묶음의 두 날짜 자리가 같다
    assert rows[refs[0]][0] < rows[refs[0]][1], rows  # 접수일 · 배송일


def test_sheets_outside_the_common_model_are_given_as_before() -> None:
    admin = filed(OFFICE_BOOK, OFFICE_MAP)
    with with_tenant(admin.tenant):
        other = jobs.create(Job.Kind.WRITE, {"sheet": "repairs", "lines": []})
    _order(admin, "[문구점] [오전 9:00] 볼펜 20EA")
    assert [j.pk for j in _claim(admin)] == [other.pk]
