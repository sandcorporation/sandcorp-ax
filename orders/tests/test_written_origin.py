"""엑셀에 쓴 주문도 누가(확인한 사람)·언제가 보인다(#33)."""

from datetime import timedelta

import pytest
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant

from accounts.testing import Seat
from axhelper.excel import FakeExcel, SheetMap
from axhelper.loop import Helper
from connector.fake_helper import LocalServer
from connector.models import Write
from orders import ledger, services
from orders.tests.test_hints import T0, _confirm, _load, _paste

pytestmark = pytest.mark.usefixtures("recorded_drafts")

FULL = {"received_at": "B", "customer_code": "C", "customer_name": "D", "code": "E", "qty": "F",
        "unit": "G", "at": "H", "by": "I", "source": "J"}  # fmt: skip
NO_WHO = {k: v for k, v in FULL.items() if k not in ("at", "by", "source")}


def _written(a: Seat, columns: dict[str, str]) -> ledger.Row:
    _load(a)
    excel = FakeExcel({"주문장부": {1: {"A": "id"}}})
    helper = Helper(LocalServer(a.tenant), excel, {"orders": SheetMap("주문장부", "A", columns)})
    m = _paste(a, "[선우길] [오전 5:50] 상토 삼십포")
    assert _confirm(a, m, timedelta(seconds=10)) == 303
    with use_clock(FixedClock(T0 + timedelta(minutes=1))):
        assert helper.tick() == 1
        helper.send_snapshots()
    with with_tenant(a.tenant):
        assert Write.objects.get().status == "done"
        rows, sheet = services.ledger()
    (row,) = rows
    assert row.id in sheet  # 엑셀 사본의 줄
    return row


def test_written_order_keeps_who_and_when(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    row = _written(a, FULL)
    assert (row.by, row.at[:10]) == (a.user.get_username(), "2026-04-14")


def test_written_order_keeps_who_and_when_without_those_columns(
    two_tenants: tuple[Seat, Seat],
) -> None:
    a, _ = two_tenants
    row = _written(a, NO_WHO)
    assert (row.by, row.at[:10], row.source) == (a.user.get_username(), "2026-04-14", "카톡")
    assert ledger.row_origin(row).endswith(f"입력 {a.user.get_username()}")
