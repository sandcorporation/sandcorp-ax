"""엑셀 포트. 이 판(#8)은 읽기만 한다 — 포트에 쓰기 메서드가 없다."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass(frozen=True, slots=True)
class SheetMap:
    """시트 하나를 읽는 법: 탭 이름, 머리 줄, id 열, 읽을 열(서버 칸 이름 → 열 글자)."""

    tab: str
    id_col: str
    columns: dict[str, str]
    header_row: int = 1


@dataclass(frozen=True, slots=True)
class Row:
    row: int
    id: str
    values: dict[str, Any]


class ExcelPort(Protocol):
    def read(self, sheet: SheetMap) -> list[Row]: ...


def _col(letter: str) -> int:
    n = 0
    for ch in letter.upper():
        n = n * 26 + ord(ch) - 64
    return n


@dataclass
class FakeExcel:
    """시험용: 탭 이름 → {줄 번호: {열 글자: 값}}."""

    tabs: dict[str, dict[int, dict[str, Any]]] = field(default_factory=dict)

    def read(self, sheet: SheetMap) -> list[Row]:
        cells = self.tabs.get(sheet.tab, {})
        rows = []
        for n in sorted(cells):
            if n <= sheet.header_row:
                continue
            line = cells[n]
            values = {name: line.get(col) for name, col in sheet.columns.items()}
            if not any(v not in (None, "") for v in values.values()):
                continue
            rows.append(Row(n, str(line.get(sheet.id_col) or "").strip(), values))
        return rows


class ComExcel:  # pragma: no cover — Windows·Excel 이 있어야 돈다(PR 검사 밖 스모크)
    """Excel COM: 열린 통합 문서에 붙어 읽는다. 안 열려 있으면 숨은 Excel 로 열어 읽고 닫는다."""

    def __init__(self, path: str) -> None:
        self.path = path

    def read(self, sheet: SheetMap) -> list[Row]:
        import pythoncom  # type: ignore[import-untyped]
        import win32com.client  # type: ignore[import-untyped]

        pythoncom.CoInitialize()
        opened_here = None
        try:
            try:
                book = win32com.client.GetObject(self.path)
            except Exception:
                app = win32com.client.DispatchEx("Excel.Application")
                app.Visible = False
                app.DisplayAlerts = False
                book = app.Workbooks.Open(self.path, ReadOnly=True)
                opened_here = app
            ws = book.Worksheets(sheet.tab)
            last = ws.UsedRange.Row + ws.UsedRange.Rows.Count - 1
            cols = {**sheet.columns, "__id": sheet.id_col}
            rows = []
            for n in range(sheet.header_row + 1, last + 1):
                got = {name: ws.Cells(n, _col(c)).Value for name, c in cols.items()}
                key = got.pop("__id")
                if not any(v not in (None, "") for v in got.values()):
                    continue
                rows.append(Row(n, str(key or "").strip(), got))
            return rows
        finally:
            if opened_here is not None:
                opened_here.Workbooks.Close()
                opened_here.Quit()
            pythoncom.CoUninitialize()
