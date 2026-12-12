"""장부 한 줄의 칸(`flow.cells`) — 도우미가 엑셀에 쓰는 글자. DB 없음."""

from datetime import date
from decimal import Decimal

import pytest

from orders.flow import cells
from orders.models import OrderLine


@pytest.mark.parametrize(
    ("stored", "written"),
    [
        ("10.000", "10"),
        ("20.000", "20"),
        ("100.000", "100"),
        ("1000.000", "1000"),
        ("2.500", "2.5"),
        ("0.500", "0.5"),
        ("7.000", "7"),
    ],
)
def test_quantity_is_written_without_exponent_or_trailing_zeros(stored: str, written: str) -> None:
    line = OrderLine(received_on=date(2026, 12, 12), qty=Decimal(stored))
    assert cells(line)["qty"] == written
