"""올린 장부 파일(.xlsx 통째·CSV)에서 탭별 머리 줄을 읽어 `SheetHeader` 에 두고, 확인된 맞춤의
탭은 `snapshots.receive` 로 사본을 만든다.

바이트는 키트 저장소에 두고, .xlsx 는 마지막 하나·CSV 는 탭(파일 이름)마다 마지막 하나만 남긴다.
도우미 머리 줄이나 도우미 사본이 들어온 탭(`helper_tabs`)은 파일로 덮지 않는다.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import unicodedata
import zipfile
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from functools import partial
from typing import Any

from django.contrib.auth.models import User
from django.db import transaction
from openpyxl import load_workbook
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.errors import InvalidArgs
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.storage.policy import purpose
from sandcorp_kit.storage.service import discard_file, put_bytes, read_bytes

from axhelper.excel import (
    HEADER_SCAN_ROWS,
    MAX_TABS,
    col_index,
    header_values,
    pick_header_row,
)
from connector import cells, mapping, snapshots
from connector.common_model import KINDS
from connector.models import LedgerFile, SheetBinding, SheetHeader, Snapshot, SnapshotRow
from intake import flows

MAX_BYTES = snapshots.MAX_BYTES
MAX_ROWS = snapshots.MAX_ROWS  # 탭마다 머리 줄 아래 자료 줄
MAX_UNPACKED = 100 * 1024 * 1024  # .xlsx(압축)를 푼 크기
CSV_ENCODINGS = ("utf-8-sig", "cp949")
_OLE = b"\xd0\xcf\x11\xe0"  # 암호 건 .xlsx 와 옛 .xls 의 꼴
_XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

PURPOSE = purpose(
    "ledger_file",
    max_size=MAX_BYTES,
    content_types=(_XLSX, "text/csv"),
    write_scope="flow.manage",
    read_scope="flow.manage",
)


class FileRejected(Exception):
    """읽을 수 없는 파일 — 저장 자료는 그대로다. 메시지가 화면의 한 줄 오류다."""


@dataclass(frozen=True, slots=True)
class Tab:
    """탭 하나의 위쪽 줄들과, 값이 있는 줄 수."""

    top: list[list[Any]]
    filled: int

    def data_rows(self, header_row: int) -> int:
        return self.filled - sum(1 for row in self.top[:header_row] if _filled(row))


@dataclass(frozen=True, slots=True)
class Book:
    """`pick_header_row` 가 읽는 꼴."""

    sheets: dict[str, Tab]

    def header(self, tab: str, row: int) -> list[str]:
        top = self.sheets[tab].top
        return header_values(top[row - 1]) if row <= len(top) else []


@dataclass(frozen=True, slots=True)
class Uploaded:
    tabs: list[str]  # 머리 줄을 담은 탭
    skipped: list[str]  # 도우미가 읽은 탭이라 그대로 둔 탭
    copies: Copies


@dataclass
class Copies:
    results: list[str]  # 만든 사본마다 들어온 줄 수와, 빠진 줄이 있으면 그 수·까닭
    errors: list[str]  # 사본을 만들지 못한 탭의 까닭


def _filled(row: Sequence[Any]) -> bool:
    return any(v not in (None, "") for v in row)


def _scan(rows: Iterable[Sequence[Any]]) -> Tab:
    top: list[list[Any]] = []
    filled = 0
    for n, row in enumerate(rows):
        if n < HEADER_SCAN_ROWS:
            top.append(list(row))
        if _filled(row):
            filled += 1
            if filled > MAX_ROWS + HEADER_SCAN_ROWS:
                raise _too_many_rows()
    return Tab(top, filled)


def _too_many_rows() -> FileRejected:
    return FileRejected(f"한 탭의 줄은 {MAX_ROWS:,}줄까지입니다")


def _xlsx(data: bytes) -> dict[str, Tab]:
    if data.startswith(_OLE):
        raise FileRejected("암호가 걸렸거나 옛 형식(.xls)이라 읽을 수 없습니다")
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as packed:
            if sum(i.file_size for i in packed.infolist()) > MAX_UNPACKED:
                raise FileRejected("파일 안의 자료가 너무 큽니다")
        book = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        if len(book.worksheets) > MAX_TABS:
            raise FileRejected(f"탭은 {MAX_TABS}개까지입니다")
        out = {}
        for sheet in book.worksheets:
            sheet.reset_dimensions()  # 파일에 적힌 크기는 틀릴 수 있다
            out[sheet.title] = _scan(sheet.iter_rows(values_only=True))
        return out
    except FileRejected:
        raise
    except Exception as e:  # openpyxl 은 깨진 파일에 여러 예외를 낸다
        raise FileRejected("깨진 파일이라 읽을 수 없습니다") from e


def _csv_tab(name: str) -> str:
    return name[: -len(".csv")].strip()


def _decode(data: bytes) -> str:
    for encoding in CSV_ENCODINGS:
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise FileRejected("UTF-8 이나 CP949 로 저장한 CSV 만 읽습니다")


def _csv(name: str, data: bytes) -> dict[str, Tab]:
    tab = _csv_tab(name)
    if not tab or len(tab) > 100:
        raise FileRejected("파일 이름(탭 이름)은 1~100자입니다")
    text = _decode(data)
    if "\x00" in text:
        raise FileRejected("깨진 파일이라 읽을 수 없습니다")
    try:
        return {tab: _scan(csv.reader(io.StringIO(text, newline="")))}
    except csv.Error as e:
        raise FileRejected("깨진 파일이라 읽을 수 없습니다") from e


def _read(name: str, data: bytes) -> Book:
    lower = name.lower()
    if lower.endswith(".xlsx"):
        book = Book(_xlsx(data))
    elif lower.endswith(".csv"):
        book = Book(_csv(name, data))
    else:
        raise FileRejected(".xlsx 나 .csv 파일을 올리세요")
    if not any(t.filled for t in book.sheets.values()):
        raise FileRejected("읽을 줄이 없습니다")
    return book


def upload(principal: Principal, user: User, name: str, data: bytes) -> Uploaded:
    """파일을 다 읽어 본 뒤에야 저장한다 — `FileRejected` 면 아무것도 바뀌지 않는다."""
    if len(data) > MAX_BYTES:
        raise FileRejected(f"파일은 {MAX_BYTES // 1024 // 1024}MB 까지입니다")
    name = unicodedata.normalize("NFC", name)  # macOS 는 한글 이름을 풀어 보낸다
    book = _read(name, data)
    mapped = {s["tab"]: s["header_row"] for s in mapping.sheets().values()}
    heads = {}
    for tab, sheet in book.sheets.items():
        row = mapped.get(tab) or pick_header_row(book, tab)
        if sheet.data_rows(row) > MAX_ROWS:
            raise _too_many_rows()
        heads[tab] = (row, book.header(tab, row))
    is_csv = name.lower().endswith(".csv")
    stored = put_bytes(
        principal,
        PURPOSE.name,
        name=name,
        data=data,
        content_type="text/csv" if is_csv else _XLSX,
    )
    try:
        kept, skipped = _keep(user, stored.pk, next(iter(heads)) if is_csv else "", heads)
    except BaseException:
        discard_file(stored)
        raise
    return Uploaded(kept, skipped, copy_mapped(kept))


def helper_tabs() -> set[str]:
    """도우미 머리 줄이나 도우미 사본이 들어온 탭. 부른 쪽 트랜잭션에서 돈다."""
    headed = SheetHeader.objects.select_for_update().filter(file__isnull=True)
    copied = Snapshot.objects.filter(source=Snapshot.Source.HELPER).values("sheet")
    bound = SheetBinding.objects.filter(kind__in=copied)
    return set(headed.values_list("tab", flat=True)) | set(bound.values_list("tab", flat=True))


@transaction.atomic
def _keep(
    user: User, file_id: str, slot: str, heads: dict[str, tuple[int, list[str]]]
) -> tuple[list[str], list[str]]:
    """`slot` 은 CSV 면 탭 이름, .xlsx 면 빈 글. (머리 줄을 담은 탭, 그대로 둔 탭)"""
    at = now()
    before = LedgerFile.objects.select_for_update().filter(tab=slot).first()
    kept, _ = LedgerFile.objects.update_or_create(
        tab=slot, defaults={"file_id": file_id, "uploaded_by": user, "uploaded_at": at}
    )
    if before is not None:
        transaction.on_commit(partial(discard_file, before.file))
    helper_read = helper_tabs()
    for tab, (row, values) in heads.items():
        if tab not in helper_read:
            SheetHeader.objects.update_or_create(
                tab=tab,
                defaults={"header_row": row, "values": values, "read_at": at, "file": kept},
            )
    if not slot:  # 새 통합 문서에 없는 탭은 지운다. CSV 는 다른 탭을 지우지 않는다.
        SheetHeader.objects.filter(file=kept).exclude(tab__in=heads).delete()
    return [t for t in heads if t not in helper_read], [t for t in heads if t in helper_read]


def reread(header: SheetHeader, row: int) -> None:
    """저장한 파일에서 그 탭의 머리 줄을 `row` 번 줄로 다시 읽는다."""
    assert header.file is not None
    stored = header.file.file
    book = _read(stored.name, read_bytes(stored))
    if header.tab not in book.sheets:
        raise FileRejected(f"{header.tab}: 올린 파일에 없는 탭입니다")
    header.header_row, header.values, header.read_at = row, book.header(header.tab, row), now()
    header.save(update_fields=["header_row", "values", "read_at"])


# ── 사본 ─────────────────────────────────────────────────────────────────────────────────


def _all_rows(name: str, data: bytes, tabs: set[str]) -> dict[str, list[Sequence[Any]]]:
    """저장한(이미 다 읽어 본) 파일에서 그 탭들의 모든 줄."""
    if name.lower().endswith(".csv"):
        return {_csv_tab(name): list(csv.reader(io.StringIO(_decode(data), newline="")))}
    book = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    out: dict[str, list[Sequence[Any]]] = {}
    for sheet in book.worksheets:
        if sheet.title in tabs:
            sheet.reset_dimensions()
            out[sheet.title] = list(sheet.iter_rows(values_only=True))
    return out


@transaction.atomic
def copy_mapped(tabs: Iterable[str] | None = None) -> Copies:
    """확인된 맞춤의 탭(`tabs` 가 있으면 그 가운데)마다 저장한 마지막 파일에서 사본을 만든다.

    도우미 탭과 머리 줄이 바뀐 탭은 그대로 둔다. 만든 사본의 결과와 만들지 못한 까닭을 돌려준다.
    """
    wanted = None if tabs is None else set(tabs)
    found = SheetHeader.objects.filter(file__isnull=False)
    headers = {h.tab: h for h in found.select_related("file__file", "file__uploaded_by")}
    owned = helper_tabs()
    bindings = {b.kind: b for b in SheetBinding.objects.filter(version__gt=0)}
    order = list(KINDS)
    todo: dict[LedgerFile, list[tuple[str, mapping.MappedSheet]]] = {}
    for kind, sheet in sorted(
        mapping.sheets().items(),
        key=lambda s: order.index(s[0]) if s[0] in order else len(order),
    ):
        header = headers.get(sheet["tab"])
        if header is None or sheet["tab"] in owned:
            continue
        if wanted is not None and sheet["tab"] not in wanted:
            continue
        if not mapping.header_moved(bindings[kind], header):
            assert header.file is not None
            todo.setdefault(header.file, []).append((kind, sheet))
    made = []
    for file, sheets in todo.items():
        stored = file.file
        rows = _all_rows(stored.name, read_bytes(stored), {s["tab"] for _, s in sheets})
        made += [_copy(kind, sheet, rows.get(sheet["tab"], []), file) for kind, sheet in sheets]
    return Copies([r for r, _ in made if r], [e for _, e in made if e])


def _copy(
    kind: str, sheet: mapping.MappedSheet, rows: list[Sequence[Any]], file: LedgerFile
) -> tuple[str, str]:
    """탭 하나의 사본을 만들고 (결과, 오류)를 돌려준다. 못 읽는 줄이 있으면 사본을 그대로 두고
    오류만."""
    columns = {name: col_index(letter) - 1 for name, letter in sheet["columns"].items()}
    id_at = col_index(sheet["id_col"]) - 1 if sheet["id_col"] else -1
    key_max = SnapshotRow._meta.get_field("key").max_length or 0
    lines: list[dict[str, Any]] = []
    bad: list[str] = []
    for n, row in enumerate(rows, 1):
        if n <= sheet["header_row"]:
            continue
        sent = {name: row[i] if i < len(row) else None for name, i in columns.items()}
        if not any(str(v).strip() for v in sent.values() if v is not None):
            continue
        key = cells.file_key(row[id_at] if 0 <= id_at < len(row) else None)
        try:
            if len(key) > key_max:
                raise cells.Unreadable(f"코드: {key_max}자를 넘는 값")
            values = cells.from_file(kind, sent)
            for flow in flows.for_sheet(kind):
                if problem := flow.row_problem(kind, key, values):
                    raise cells.Unreadable(problem)
        except cells.Unreadable as e:
            bad.append(f"{n}번째 줄 {e}")
            continue
        lines.append({"row": n, "id": key, "values": values})
    if bad:
        more = f" 외 {len(bad) - 1}줄" if len(bad) > 1 else ""
        return "", f"{sheet['tab']}: {bad[0]}{more}"
    text = json.dumps(lines, ensure_ascii=False, sort_keys=True, default=str)
    try:
        snapshots.receive(kind, hashlib.sha256(text.encode()).hexdigest(), lines, file=file)
    except InvalidArgs as e:
        return "", f"{sheet['tab']}: {e}"
    return _result(kind, [line["id"] for line in lines]), ""


_COUNTERS = {"customers": "곳", "products": "개"}


def _result(kind: str, ids: list[str]) -> str:
    """「거래처 2곳 들어옴 · 3줄 빠짐(코드 없음 1, 코드 겹침 2)」. 거래처·품목은 코드가 없거나
    겹친 줄이 빠진다(`snapshots.receive`). 주문 줄은 모두 사본에 남는다."""
    if kind not in KINDS:
        return ""
    if kind not in _COUNTERS:
        return f"{KINDS[kind]} {len(ids)}줄 들어옴"
    repeated = sum(n for key, n in Counter(ids).items() if key and n > 1)
    why = {"코드 없음": ids.count(""), "코드 겹침": repeated}
    dropped = sum(why.values())
    line = f"{KINDS[kind]} {len(ids) - dropped}{_COUNTERS[kind]} 들어옴"
    if dropped:
        said = ", ".join(f"{name} {n}" for name, n in why.items() if n)
        line += f" · {dropped}줄 빠짐({said})"
    return line
