"""변경·취소는 원래 줄(엑셀에 쓰인 줄이든 안 쓰인 확인 주문이든)을 고친다 — 새 줄은 없다."""

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant

from accounts.testing import Seat
from axhelper.excel import FakeExcel, SheetMap
from axhelper.loop import Helper
from connector.fake_helper import LocalServer
from orders import reference
from orders.models import Message, OrderLine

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
    with use_clock(FixedClock(T0 + at + timedelta(seconds=10))):
        assert seat.client.post(seat.url(f"m/{m.id}/"), form).status_code == 303
    return m


def _setup(seat: Seat) -> None:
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
        assert list(OrderLine.objects.values_list("id", "qty")) == [("XL1", Decimal(3))]
    with with_tenant(b.tenant):
        assert not OrderLine.objects.exists()


def test_cancel_of_unwritten_confirmed_order(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    _setup(a)
    _say(a, "[박말순] [오전 7:00] 석회고토 다섯포", timedelta())
    cancel = _say(a, "[박말순] [오전 9:00] 석회고토 취소해주세요", timedelta(minutes=1))
    assert cancel.draft["kind"] == "cancel"
    with with_tenant(a.tenant):
        ((line_id, status),) = OrderLine.objects.values_list("id", "status")
    assert status == "취소"  # 새 주문이 아니라 원래 줄

    excel = FakeExcel({"주문장부": {1: HEADER}})
    with use_clock(FixedClock(T0 + timedelta(minutes=2))):
        assert Helper(LocalServer(a.tenant), excel, {"orders": ORDERS}).tick() == 2
    rows = excel.saved["주문장부"]
    assert sorted(rows) == [1, 2]
    assert (rows[2]["A"], rows[2]["H"]) == (line_id, "취소")
