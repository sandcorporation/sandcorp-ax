"""COM 칸에 넣을 값(`com_value`) — Windows·Excel 없이."""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from axhelper.excel import ComExcel, SheetMap, com_value


@pytest.mark.parametrize("text", ["=1+1", "+1", "-1", "@a", "'a"])
def test_text_with_a_leading_sign_is_marked_as_text(text: str) -> None:
    assert com_value(text) == f"'{text}"


@pytest.mark.parametrize(
    "value", [3, -2.5, date(2026, 4, 14), datetime(2026, 4, 14, 9), "", None, "복합비료 1-2"]
)
def test_other_values_go_in_as_they_are(value: Any) -> None:
    assert com_value(value) is value


def test_com_put_writes_the_marked_value() -> None:
    cells: defaultdict[tuple[int, int], SimpleNamespace] = defaultdict(SimpleNamespace)
    ws = SimpleNamespace(Cells=lambda row, col: cells[row, col])
    excel = ComExcel("ledger.xlsx")
    excel._app = SimpleNamespace(Ready=True, Interactive=True)
    excel._book = SimpleNamespace(ReadOnly=False, Worksheets=lambda tab: ws)

    excel.put(SheetMap("주문장부", "A", {}), 2, {"A": "N1", "B": "=1+1", "C": 3})

    assert {at: c.Value for at, c in cells.items()} == {(2, 1): "N1", (2, 2): "'=1+1", (2, 3): 3}
