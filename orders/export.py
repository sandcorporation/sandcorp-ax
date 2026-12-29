"""쓰기 대기 줄을 엑셀 장부 꼴의 파일로. 저장하지 않는다.

칸 차례·머리 글은 주문 맞춤대로(없으면 공용 모형 주문 칸). 줄 id 마다 한 행이고, 사본에 있는 줄은
사본 값에 앱이 바꾼 칸만 겹친다 — 손 편집한 칸을 비우지 않는다. 끝 열 「구분」이 새 줄·고침·취소.
"""

from __future__ import annotations

import io
import math
import re
from collections.abc import Mapping, Sequence
from datetime import date
from typing import Any

from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE

from axhelper.excel import col_index
from connector import mapping, snapshots
from connector.common_model import FIELDS
from connector.models import ColumnMap
from intake import writes
from orders import flow, ledger, services
from orders.models import OrderLine

Cell = str | int | float | date | None
MARK = "구분"
NEW, CHANGED, CANCELLED = "새 줄", "고침", "취소"
_TAB_CHARS = re.compile(r"[\[\]:*?/\\]")


def _lines(ids: Sequence[str], priced: Mapping[str, int]) -> list[tuple[dict[str, Any], str]]:
    """(줄 값, 구분). `ids` 는 대기 쓰기의 줄, `priced` 는 단가 일감의 줄 id → 단가.
    엑셀에 들어간 적 없이 취소된 줄은 뺀다."""
    waiting = set(ids)
    every = list(dict.fromkeys([*ids, *priced]))
    copies = snapshots.values(services.SHEET, every)
    lines = {x.ref: x for x in OrderLine.objects.filter(ref__in=every)}
    done = writes.written(every)
    out: list[tuple[dict[str, Any], str]] = []
    for ref in every:
        copy, line = copies.get(ref), lines.get(ref)
        changed: dict[str, Any] = {}
        if line is not None and (ref in waiting or copy is None):
            changed = flow.write_cells(line, copy)
        if ref in priced:
            changed["price"] = priced[ref]
        values = {**(copy or {}), **changed, "id": ref}
        entered = copy is not None or ref in done or ref not in waiting
        cancelled = values.get("status") == ledger.CANCELLED
        if cancelled and not entered:
            continue
        out.append((values, CANCELLED if cancelled else CHANGED if entered else NEW))
    return out


def _layout() -> tuple[str, list[tuple[str, str]]]:
    """(탭 이름, 열마다 (머리 글, 모형 칸 — 빈 글이면 비운다))."""
    labels = {f.name: f.label for f in FIELDS[services.SHEET]}
    binding = mapping.sheets().get(services.SHEET)
    if binding is None:
        return "주문", [("id", "id"), *((label, name) for name, label in labels.items())]
    columns: dict[int, tuple[str, str]] = {}
    for m in ColumnMap.objects.filter(kind=services.SHEET, confirmed_at__isnull=False):
        header = m.header or labels.get(m.model_field, "")
        columns[col_index(m.column)] = (header, m.model_field)
    if binding["id_col"]:
        at = col_index(binding["id_col"])
        columns[at] = (columns.get(at, ("", ""))[0] or "id", "id")
    else:
        columns[max(columns, default=0) + 1] = ("id", "id")
    return binding["tab"], [columns.get(i, ("", "")) for i in range(1, max(columns) + 1)]


def _value(kind: str, raw: object) -> Cell:
    if raw is None or raw == "":
        return None
    text = str(raw)
    try:
        if kind == "number" and math.isfinite(n := float(text)):
            return int(n) if n.is_integer() else n
        if kind in ("date", "soft_date"):
            return date.fromisoformat(text)
    except ValueError:
        pass
    return text


def unpriced(ids: Sequence[str], priced: Mapping[str, int]) -> int:
    """파일에 실릴 줄 가운데 단가가 빈 줄 수(취소 줄 제외)."""
    return sum(
        mark != CANCELLED and values.get("price") in (None, "")
        for values, mark in _lines(ids, priced)
    )


def build(ids: Sequence[str], priced: Mapping[str, int]) -> bytes:
    tab, columns = _layout()
    kinds = {f.name: f.type for f in FIELDS[services.SHEET]}
    lines = _lines(ids, priced)
    # 맞춤에 단가 열이 없어도 넣은 단가는 파일에서 빠지지 않는다(#326)
    if all(name != "price" for _, name in columns) and any(v.get("price") for v, _ in lines):
        columns.append(
            (next(f.label for f in FIELDS[services.SHEET] if f.name == "price"), "price")
        )
    rows: list[list[Cell]] = [[*(header for header, _ in columns), MARK]]
    rows += [
        [*(_value(kinds.get(name, ""), values.get(name)) for _, name in columns), mark]
        for values, mark in lines
    ]
    book = Workbook()
    sheet = book.worksheets[0]
    sheet.title = _TAB_CHARS.sub(" ", tab)[:31]
    for r, row in enumerate(rows, start=1):
        for c, value in enumerate(row, start=1):
            if isinstance(value, str):
                cell = sheet.cell(r, c, ILLEGAL_CHARACTERS_RE.sub("", value))
                cell.data_type = "s"  # `=` 로 시작해도 수식이 아니라 글
            else:
                sheet.cell(r, c, value)
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()
