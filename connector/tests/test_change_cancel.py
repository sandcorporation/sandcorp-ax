"""변경·취소는 원래 줄(엑셀에 쓰인 줄이든 안 쓰인 확인 주문이든)을 고친다 — 새 줄은 없다."""

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant

from accounts.testing import Seat
from axhelper.excel import FakeExcel, SheetMap
from axhelper.loop import Helper
from connector.fake_helper import LocalServer
from connector.models import Job, Write
from connector.testing import bind, job_of
from intake import flows
from intake.models import LedgerEntry, Message
from orders import reference
from orders.models import OrderLine

pytestmark = pytest.mark.usefixtures("recorded_drafts")

DATA = Path(__file__).parents[2] / "orders" / "tests" / "data" / "reference.json"
T0 = datetime(2026, 4, 14, 0, 0, tzinfo=UTC)
DAY = "--------------- 2026년 4월 14일 화요일 ---------------\n"
ORDERS = SheetMap(
    tab="주문장부",
    id_col="A",
    columns={
        "received_at": "B",
        "customer_code": "C",
        "customer_name": "D",
        "code": "E",
        "qty": "F",
        "unit": "G",
        "status": "H",
    },
)
HEADER = {"A": "id", "B": "받은 날", "C": "거래처", "D": "이름", "E": "품목", "F": "수량"}


def _say(seat: Seat, line: str, at: timedelta) -> Message:
    with use_clock(FixedClock(T0 + at)):
        assert seat.client.post(seat.url(), {"text": DAY + line}).status_code == 303
    with with_tenant(seat.tenant):
        m = Message.objects.filter(state="pending").get()
    d = m.draft
    form: dict[str, Any] = {
        "kind": d["kind"],
        "customer": d["customer"]["code"],
        "lines": str(len(d["lines"])),
        "delivery_date": d["delivery_date"],
        "note": d["note"],
        "link": d["selected_links"],
    }
    for i, x in enumerate(d["lines"]):
        form |= {f"code-{i}": x["code"], f"qty-{i}": str(x["qty"]), f"unit-{i}": x["unit"]}
    with with_tenant(seat.tenant):
        form["draft-version"] = flows.version(m)
    with use_clock(FixedClock(T0 + at + timedelta(seconds=10))):
        assert seat.client.post(seat.url(f"m/{m.id}/"), form).status_code == 303
    return m


def _setup(seat: Seat) -> None:
    bind(seat.tenant, {"orders": ORDERS})
    with with_tenant(seat.tenant):
        reference.replace(json.loads(DATA.read_text()))


def test_change_fixes_the_written_row(two_tenants: tuple[Seat, Seat]) -> None:
    a, b = two_tenants
    _setup(a)
    excel = FakeExcel(
        {"주문장부": {1: HEADER, 2: {"A": "XL1", "B": "2026-04-13", "C": "C001", "D": "박말순",
                                    "E": "F04", "F": 5, "G": "포", "H": "정상", "I": "기사 갑"}}}
    )  # fmt: skip
    helper = Helper(LocalServer(a.tenant), excel, {"orders": ORDERS})
    with use_clock(FixedClock(T0)):
        helper.send_snapshots()

    m = _say(a, "[박말순] [오전 9:00] 석회고토 세포로 바꿔줘요", timedelta(minutes=1))
    assert m.draft["kind"] == "change"
    with use_clock(FixedClock(T0 + timedelta(minutes=2))):
        assert helper.tick() == 1
    rows = excel.saved["주문장부"]
    assert sorted(rows) == [1, 2]  # 줄 수 그대로
    assert (rows[2]["A"], rows[2]["F"], rows[2]["I"]) == ("XL1", "3", "기사 갑")
    with with_tenant(a.tenant):
        assert list(OrderLine.objects.values_list("ref", "qty")) == [("XL1", Decimal(3))]
    with with_tenant(b.tenant):
        assert not OrderLine.objects.exists()


def test_cancel_of_unwritten_confirmed_order(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    _setup(a)
    _say(a, "[박말순] [오전 7:00] 석회고토 다섯포", timedelta())
    cancel = _say(a, "[박말순] [오전 9:00] 석회고토 취소해주세요", timedelta(minutes=1))
    assert cancel.draft["kind"] == "cancel"
    with with_tenant(a.tenant):
        ((line_id, status),) = OrderLine.objects.values_list("ref", "status")
    assert status == "취소"  # 새 주문이 아니라 원래 줄

    excel = FakeExcel({"주문장부": {1: HEADER}})
    with use_clock(FixedClock(T0 + timedelta(minutes=2))):
        assert Helper(LocalServer(a.tenant), excel, {"orders": ORDERS}).tick() == 2
    rows = excel.saved["주문장부"]
    assert sorted(rows) == [1, 2]
    assert (rows[2]["A"], rows[2]["H"]) == (line_id, "취소")


def test_same_excel_id_in_two_tenants_blocks_neither(two_tenants: tuple[Seat, Seat]) -> None:
    """줄 키는 서버가 만든다. 고객 엑셀 id 는 (테넌트, 시트) 안에서만 겹치지 않으면 된다."""
    for n, seat in enumerate(two_tenants):
        _setup(seat)
        excel = FakeExcel(
            {"주문장부": {1: HEADER, 2: {"A": "XL1", "B": "2026-04-13", "C": "C001", "D": "박말순",
                                        "E": "F04", "F": 5, "G": "포", "H": "정상"}}}
        )  # fmt: skip
        helper = Helper(LocalServer(seat.tenant), excel, {"orders": ORDERS})
        with use_clock(FixedClock(T0)):
            helper.send_snapshots()
        _say(seat, "[박말순] [오전 9:00] 석회고토 세포로 바꿔줘요", timedelta(minutes=1 + n))
        with use_clock(FixedClock(T0 + timedelta(minutes=5))):
            assert helper.tick() == 1
        assert excel.saved["주문장부"][2]["F"] == "3"
    for seat in two_tenants:
        with with_tenant(seat.tenant):
            ((ref, qty, pk),) = OrderLine.objects.values_list("ref", "qty", "id")
            assert (ref, qty, len(pk)) == ("XL1", Decimal(3), 26)


def test_link_and_dup_fields_with_other_tenant_ids_touch_nothing(
    two_tenants: tuple[Seat, Seat],
) -> None:
    a, b = two_tenants
    _setup(a)
    _setup(b)
    _say(a, "[박말순] [오전 7:00] 석회고토 다섯포", timedelta())
    with with_tenant(a.tenant):
        ((theirs, before),) = OrderLine.objects.values_list("ref", "qty")
    with use_clock(FixedClock(T0 + timedelta(minutes=1))):
        line = "[박말순] [오전 9:00] 석회고토 세포로 바꿔줘요"
        assert b.client.post(b.url(), {"text": DAY + line}).status_code == 303
    with with_tenant(b.tenant):
        m = Message.objects.get()
    d = m.draft
    form: dict[str, Any] = {
        "kind": d["kind"],
        "customer": d["customer"]["code"],
        "lines": str(len(d["lines"])),
        "delivery_date": d["delivery_date"],
        "note": d["note"],
        "link": [theirs],  # A 의 줄 id
        "dup-0": [theirs],
    }
    for i, x in enumerate(d["lines"]):
        form |= {f"code-{i}": x["code"], f"qty-{i}": str(x["qty"]), f"unit-{i}": x["unit"]}
    with with_tenant(b.tenant):
        form["draft-version"] = flows.version(m)
    assert b.client.post(b.url(f"m/{m.id}/"), form).status_code == 400  # 고를 기존 주문이 없다
    with with_tenant(a.tenant):
        assert OrderLine.objects.values_list("ref", "qty").get() == (theirs, before)
    with with_tenant(b.tenant):
        assert not OrderLine.objects.filter(ref=theirs).exists()


def test_change_of_duplicated_excel_id_is_not_written(two_tenants: tuple[Seat, Seat]) -> None:
    """같은 id 두 줄은 불일치 — 그 id 로 변경을 쓰지 않는다(서버도 도우미도)."""
    a, _ = two_tenants
    _setup(a)
    row = {"A": "XL1", "B": "2026-04-13", "C": "C001", "D": "박말순",
           "E": "F04", "F": 5, "G": "포", "H": "정상"}  # fmt: skip
    excel = FakeExcel({"주문장부": {1: HEADER, 2: dict(row), 3: dict(row)}})
    helper = Helper(LocalServer(a.tenant), excel, {"orders": ORDERS})
    with use_clock(FixedClock(T0)):
        helper.send_snapshots()

    m = _say(a, "[박말순] [오전 9:00] 석회고토 세포로 바꿔줘요", timedelta(minutes=1))
    assert m.draft["kind"] == "change"
    with with_tenant(a.tenant):
        write = Write.objects.get()
        assert write.status == "mismatch"
        assert not Job.objects.filter(status__in=("open", "leased")).exists()
        assert LedgerEntry.objects.get(action="write_mismatch").data["duplicate"] == ["XL1"]
    with use_clock(FixedClock(T0 + timedelta(minutes=2))):
        assert helper.tick() == 0
    assert excel.puts == 0
    assert 'ax-dot">불일치<' in a.client.get(a.url("writes/")).content.decode()
    r = a.client.post(a.url(f"m/{m.id}/"), {"action": "resend"})
    assert r.status_code == 409  # 엑셀에서 한 줄을 지우기 전엔 다시 보내도 쓰지 않는다


def test_helper_does_not_write_an_id_found_twice() -> None:
    """서버 사본이 늦어도 도우미는 같은 id 두 줄이면 쓰지 않고 불일치로 보고한다."""
    row = {"A": "XL1", "B": "2026-04-13", "F": 5}
    excel = FakeExcel({"주문장부": {1: HEADER, 2: dict(row), 3: dict(row)}})

    class Server:
        def get(self, path: str) -> Any:
            return {}

        def post(self, path: str, data: dict[str, Any], *, compress: bool = False) -> Any:
            return {}

    job = {
        "id": "J1",
        "attempt": 1,
        "payload": {"sheet": "orders", "lines": [{"id": "XL1", "cells": {"qty": "3"}}]},
    }
    out = Helper(Server(), excel, {"orders": ORDERS})._write(job)
    assert out == ("mismatch", {"duplicate": ["XL1"]})
    assert excel.puts == 0


def _hand_edited(seat: Seat) -> tuple[FakeExcel, Helper]:
    """도우미가 사본을 보낸 뒤 직원이 엑셀에서 이름·단위 칸을 손으로 고친 장부."""
    row = {"A": "XL1", "B": "2026-04-13", "C": "C001", "D": "박말순",
           "E": "F04", "F": 5, "G": "포", "H": "정상"}  # fmt: skip
    excel = FakeExcel({"주문장부": {1: HEADER, 2: row}})
    helper = Helper(LocalServer(seat.tenant), excel, {"orders": ORDERS})
    with use_clock(FixedClock(T0)):
        helper.send_snapshots()
    row |= {"D": "박말순(농원)", "G": "봉"}  # 사본 뒤 손 편집 — 서버는 모른다
    return excel, helper


def test_change_writes_only_changed_cells(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    _setup(a)
    excel, helper = _hand_edited(a)
    _say(a, "[박말순] [오전 9:00] 석회고토 세포로 바꿔줘요", timedelta(minutes=1))
    with with_tenant(a.tenant):
        (line,) = Job.objects.get(kind="write").payload["lines"]
    assert set(line["cells"]) <= {"qty", "note"}  # 바뀐 칸만
    with use_clock(FixedClock(T0 + timedelta(minutes=2))):
        assert helper.tick() == 1
    row = excel.saved["주문장부"][2]
    assert (row["F"], row["D"], row["G"]) == ("3", "박말순(농원)", "봉")
    with with_tenant(a.tenant):
        assert Write.objects.get().status == "done"


def test_cancel_writes_only_changed_cells(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    _setup(a)
    excel, helper = _hand_edited(a)
    _say(a, "[박말순] [오전 9:00] 석회고토 취소해주세요", timedelta(minutes=1))
    with use_clock(FixedClock(T0 + timedelta(minutes=2))):
        assert helper.tick() == 1
    row = excel.saved["주문장부"][2]
    assert (row["H"], row["F"], row["D"], row["G"]) == ("취소", 5, "박말순(농원)", "봉")


def test_writes_page_marks_old_line_of_changed_order(two_tenants: tuple[Seat, Seat]) -> None:
    """쓰기 상태: 바뀐 주문의 옛 줄은 「바뀜」, 주문 id 는 화면 글에 없다(#70)."""
    a, _ = two_tenants
    _setup(a)
    excel = FakeExcel({"주문장부": {1: HEADER}})
    helper = Helper(LocalServer(a.tenant), excel, {"orders": ORDERS})
    first = _say(a, "[박말순] [오전 7:00] 석회고토 다섯포", timedelta())
    with use_clock(FixedClock(T0 + timedelta(minutes=1))):
        assert helper.tick() == 1
    change = _say(a, "[박말순] [오전 9:00] 석회고토 세포로 바꿔줘요", timedelta(minutes=2))
    assert change.draft["kind"] == "change"
    with use_clock(FixedClock(T0 + timedelta(minutes=3))):
        assert helper.tick() == 1
        page = a.client.get(a.url("writes/")).content.decode()
    with with_tenant(a.tenant):
        line_id = OrderLine.objects.values_list("ref", flat=True).get()
    assert line_id not in page
    old = page.split(f'id="w-{first.id}"', 1)[1].split("</li>", 1)[0]
    new = page.split(f'id="w-{change.id}"', 1)[1].split("</li>", 1)[0]
    assert 'ax-dot">바뀜<' in old
    assert 'ax-dot">완료<' in new


def _vanished(a: Seat, line: str) -> FakeExcel:
    """사본에 있는 주문 줄을 사람이 엑셀에서 지운 뒤 변경·취소를 확인했다."""
    _setup(a)
    excel, helper = _hand_edited(a)
    del excel.book["주문장부"][2]
    _say(a, line, timedelta(minutes=1))
    with use_clock(FixedClock(T0 + timedelta(minutes=2))):
        assert helper.tick() == 1
    return excel


def test_change_of_row_gone_from_excel_is_missing_not_appended(
    two_tenants: tuple[Seat, Seat],
) -> None:
    a, _ = two_tenants
    excel = _vanished(a, "[박말순] [오전 9:00] 석회고토 세포로 바꿔줘요")
    assert list(excel.book["주문장부"]) == [1]  # 반쪽 줄을 덧붙이지 않는다
    with with_tenant(a.tenant):
        write = Write.objects.get()
        assert write.status == "mismatch"
        assert job_of(write).result == {"missing": ["XL1"]}
    page = a.client.get(a.url("writes/")).content.decode()
    assert "엑셀에서 줄을 찾지 못해 쓰지 않았습니다." in page


def test_cancel_of_row_gone_from_excel_is_missing_not_appended(
    two_tenants: tuple[Seat, Seat],
) -> None:
    a, _ = two_tenants
    excel = _vanished(a, "[박말순] [오전 9:00] 석회고토 취소해주세요")
    assert list(excel.book["주문장부"]) == [1]
    with with_tenant(a.tenant):
        assert job_of(Write.objects.get()).result == {"missing": ["XL1"]}


def test_change_of_written_row_gone_from_excel_and_copy_is_missing(
    two_tenants: tuple[Seat, Seat],
) -> None:
    """한 번 쓴 줄을 엑셀에서 지워 사본에도 없을 때 변경은 「있는 줄만」 — 되살리지 않는다(#108)."""
    a, _ = two_tenants
    _setup(a)
    excel = FakeExcel({"주문장부": {1: HEADER}})
    helper = Helper(LocalServer(a.tenant), excel, {"orders": ORDERS})
    _say(a, "[박말순] [오전 7:00] 석회고토 다섯포", timedelta())
    with use_clock(FixedClock(T0 + timedelta(minutes=1))):
        assert helper.tick() == 1
    del excel.book["주문장부"][2]
    with use_clock(FixedClock(T0 + timedelta(minutes=2))):
        helper.send_snapshots()
    change = _say(a, "[박말순] [오전 9:00] 석회고토 세포로 바꿔줘요", timedelta(minutes=3))
    with with_tenant(a.tenant):
        line_id = OrderLine.objects.values_list("ref", flat=True).get()
        write = Write.objects.get(message=change)
        assert job_of(write).payload["lines"][0]["update_only"] is True
    with use_clock(FixedClock(T0 + timedelta(minutes=4))):
        assert helper.tick() == 1
    assert list(excel.book["주문장부"]) == [1]
    with with_tenant(a.tenant):
        write.refresh_from_db()
        assert write.status == "mismatch"
        assert job_of(write).result == {"missing": [line_id]}
    page = a.client.get(a.url("writes/")).content.decode()
    assert "엑셀에서 줄을 찾지 못해 쓰지 않았습니다." in page
