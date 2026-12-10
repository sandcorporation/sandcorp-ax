"""엑셀 포트. 읽기와, 일감의 칸만 쓰고 저장하기."""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass(frozen=True, slots=True)
class SheetMap:
    """시트 하나를 읽고 쓰는 법: 탭 이름, id 열, 칸(서버 칸 이름 → 열 글자), 머리 줄.

    `fill_ids` 면 id 칸이 빈 줄(손 줄)에 도우미가 id 를 채운다(주문장부)."""

    tab: str
    id_col: str
    columns: dict[str, str]
    header_row: int = 1
    fill_ids: bool = False


@dataclass(frozen=True, slots=True)
class Row:
    row: int
    id: str
    values: dict[str, Any]


class Busy(Exception):
    """직원이 입력 중이거나 대화상자가 떠 있다 — 쓰지 않고 다음에."""


class ReadOnly(Exception):
    """통합 문서가 읽기 전용으로 열렸다 — 쓰지 않고 다음에."""


class SaveFailed(Exception):
    """저장 오류 — 쓴 것은 완료가 아니다."""


class ExcelPort(Protocol):
    def __enter__(self) -> Any: ...

    def __exit__(self, *exc: object) -> None: ...

    def read(self, sheet: SheetMap) -> list[Row]: ...

    def ready(self) -> None:
        """쓸 수 있는가. 아니면 `Busy`·`ReadOnly`."""

    def put(self, sheet: SheetMap, row: int, cells: dict[str, Any]) -> None:
        """줄 `row` 의 열(글자 → 값)만 쓴다."""

    def last_row(self, sheet: SheetMap) -> int: ...

    def save(self) -> None:
        """저장. 못 하면 `SaveFailed`·`ReadOnly`."""


def col_index(letter: str) -> int:
    n = 0
    for ch in letter.upper():
        n = n * 26 + ord(ch) - 64
    return n


def rows_of(sheet: SheetMap, lines: dict[int, dict[str, Any]]) -> list[Row]:
    rows = []
    for n in sorted(lines):
        if n <= sheet.header_row:
            continue
        line = lines[n]
        values = {name: line.get(col) for name, col in sheet.columns.items()}
        if not any(v not in (None, "") for v in values.values()):
            continue
        rows.append(Row(n, str(line.get(sheet.id_col) or "").strip(), values))
    return rows


@dataclass
class FakeExcel:
    """시험용: 탭 이름 → {줄 번호: {열 글자: 값}}. `saved` 는 마지막으로 저장된 모습."""

    tabs: dict[str, dict[int, dict[str, Any]]] = field(default_factory=dict)
    busy: bool = False
    read_only: bool = False
    save_fails: bool = False
    saved: dict[str, dict[int, dict[str, Any]]] = field(default_factory=dict)
    puts: int = 0

    def __enter__(self) -> FakeExcel:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def read(self, sheet: SheetMap) -> list[Row]:
        return rows_of(sheet, self.tabs.get(sheet.tab, {}))

    def ready(self) -> None:
        if self.busy:
            raise Busy
        if self.read_only:
            raise ReadOnly

    def put(self, sheet: SheetMap, row: int, cells: dict[str, Any]) -> None:
        self.ready()
        self.puts += 1
        self.tabs.setdefault(sheet.tab, {}).setdefault(row, {}).update(cells)

    def last_row(self, sheet: SheetMap) -> int:
        return max(self.tabs.get(sheet.tab, {}) or [sheet.header_row])

    def save(self) -> None:
        if self.read_only:
            raise ReadOnly
        if self.save_fails:
            raise SaveFailed
        self.saved = copy.deepcopy(self.tabs)


class ComExcel:  # pragma: no cover — Windows·Excel 이 있어야 돈다(PR 검사 밖 스모크)
    """Excel COM: 열린 통합 문서에 붙는다. 안 열려 있으면 숨은 Excel 로 열고, 끝나면 닫는다."""

    def __init__(self, path: str) -> None:
        self.path = path
        self._app: Any = None
        self._book: Any = None
        self._own = False

    def __enter__(self) -> ComExcel:
        import pythoncom  # type: ignore[import-untyped]
        import win32com.client  # type: ignore[import-untyped]

        pythoncom.CoInitialize()
        try:
            self._book = win32com.client.GetObject(self.path)
            self._app = self._book.Application
        except Exception:
            self._app = win32com.client.DispatchEx("Excel.Application")
            self._app.Visible = False
            self._app.DisplayAlerts = False
            self._book = self._app.Workbooks.Open(self.path)
            self._own = True
        return self

    def __exit__(self, *exc: object) -> None:
        import pythoncom

        if self._own:
            self._book.Close(SaveChanges=False)
            self._app.Quit()
        self._app = self._book = None
        pythoncom.CoUninitialize()

    def _ws(self, sheet: SheetMap) -> Any:
        return self._book.Worksheets(sheet.tab)

    def read(self, sheet: SheetMap) -> list[Row]:
        ws = self._ws(sheet)
        cols = {**sheet.columns, "__id": sheet.id_col}
        lines: dict[int, dict[str, Any]] = {}
        for n in range(sheet.header_row + 1, self.last_row(sheet) + 1):
            lines[n] = {c: ws.Cells(n, col_index(c)).Value for c in cols.values()}
        return rows_of(sheet, lines)

    def ready(self) -> None:
        if not self._app.Ready or not self._app.Interactive:
            raise Busy
        if self._book.ReadOnly:
            raise ReadOnly

    def put(self, sheet: SheetMap, row: int, cells: dict[str, Any]) -> None:
        self.ready()
        ws = self._ws(sheet)
        for c, v in cells.items():
            ws.Cells(row, col_index(c)).Value = v

    def last_row(self, sheet: SheetMap) -> int:
        used = self._ws(sheet).UsedRange
        return max(int(used.Row + used.Rows.Count - 1), sheet.header_row)

    def save(self) -> None:
        if self._book.ReadOnly:
            raise ReadOnly
        try:
            self._book.Save()
        except Exception as e:
            raise SaveFailed(str(e)) from e
