"""장부 맞춤(`SheetBinding`·`ColumnMap`): 확인된 것 읽기(도우미가 받는 꼴 포함), AI 제안 담기,
관리자의 확인, 도우미 설정의 `sheets` 옮기기.

판이 0인 `SheetBinding` 과 `confirmed_at` 이 없는 `ColumnMap` 은 제안이다 — 화면의 고르기 상자를
미리 채울 뿐 맞춤이 아니다.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TypedDict

from django.contrib.auth.models import User
from django.db import transaction
from django.db.models import Max
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import current_tenant
from sandcorp_kit.core.models import Tenant

from axhelper.excel import SheetMap, col_index
from connector.common_model import EXTRA_PREFIX, FIELDS, KINDS, OLD_COLUMNS
from connector.models import ColumnMap, SheetBinding, SheetHeader

_COLUMN = re.compile(r"[A-Z]{1,3}")


def version() -> int:
    """문맥 테넌트의 맞춤 판 — 종류들의 판 가운데 가장 큰 것. 확인된 맞춤이 없으면 0."""
    return SheetBinding.objects.aggregate(last=Max("version"))["last"] or 0


def confirmed_fields(kind: str) -> frozenset[str] | None:
    """그 종류에서 확인된 맞춤이 있는 모형 칸들. 확인된 `SheetBinding` 이 없으면 None."""
    if not SheetBinding.objects.filter(kind=kind, version__gt=0).exists():
        return None
    mapped = ColumnMap.objects.filter(kind=kind, confirmed_at__isnull=False).exclude(model_field="")
    return frozenset(mapped.values_list("model_field", flat=True))


class MappedSheet(TypedDict):
    """도우미가 받는 종류 하나의 맞춤. `columns` 는 모형 칸 → 열 글자."""

    tab: str
    id_col: str
    header_row: int
    columns: dict[str, str]


def sheets() -> dict[str, MappedSheet]:
    """문맥 테넌트의 확인된 맞춤, 종류별."""
    columns: dict[str, dict[str, str]] = {}
    mapped = ColumnMap.objects.filter(confirmed_at__isnull=False).exclude(model_field="")
    for kind, name, column in mapped.values_list("kind", "model_field", "column"):
        columns.setdefault(kind, {})[name] = column
    return {
        b.kind: MappedSheet(
            tab=b.tab, id_col=b.id_col, header_row=b.header_row, columns=columns.get(b.kind, {})
        )
        for b in SheetBinding.objects.filter(version__gt=0)
    }


def helper_sheets() -> dict[str, MappedSheet]:
    """도우미가 쓸 수 있는 맞춤만 — id 열이 빈 것과 CSV 파일에서 확인한 것은 뺀다."""
    from_csv = set(SheetBinding.objects.filter(from_csv=True).values_list("kind", flat=True))
    return {k: v for k, v in sheets().items() if v["id_col"] and k not in from_csv}


def unusable_kinds() -> list[str]:
    """확인한 공용 모형 종류 가운데 도우미가 쓸 수 없는 것 — 도우미 머리 줄로 다시 확인해야 한다."""
    usable = helper_sheets()
    return [k for k in KINDS if k in sheets() and k not in usable]


def customer_roles() -> dict[str, str]:
    """거래처의 확인된 맞춤에서 역할(`ColumnMap.Role`) → 그 역할을 맡은 추가 칸 이름."""
    found = ColumnMap.objects.filter(
        kind="customers", confirmed_at__isnull=False, model_field__startswith=EXTRA_PREFIX
    ).exclude(role="")
    return {
        role: name.removeprefix(EXTRA_PREFIX)
        for role, name in found.values_list("role", "model_field")
    }


def customer_extra_names() -> list[str] | None:
    """거래처의 확인된 추가 칸 이름, 열 글자 차례. 거래처의 확인된 맞춤이 아예 없으면 None."""
    found = list(
        ColumnMap.objects.filter(kind="customers", confirmed_at__isnull=False).values_list(
            "column", "model_field"
        )
    )
    if not found:
        return None
    return [
        name.removeprefix(EXTRA_PREFIX)
        for _, name in sorted(found, key=lambda f: (len(f[0]), f[0]))
        if name.startswith(EXTRA_PREFIX)
    ]


def column_letter(index: int) -> str:
    """0부터 세는 열 번호 → 열 글자."""
    letters = ""
    n = index + 1
    while n:
        n, rest = divmod(n - 1, 26)
        letters = chr(ord("A") + rest) + letters
    return letters


def header_text(header: SheetHeader, column: str) -> str:
    """읽은 머리 줄에서 그 열의 글. 없으면 빈 글."""
    i = col_index(column) - 1
    return str(header.values[i]) if i < len(header.values) else ""


def headed_columns(header: SheetHeader) -> list[str]:
    """머리 글이 있는 열들, 왼쪽부터."""
    return [column_letter(i) for i, text in enumerate(header.values) if str(text).strip()]


def header_moved(binding: SheetBinding, header: SheetHeader) -> bool:
    """확인한 뒤 머리 줄이 바뀌었나 — 머리 줄 번호와, 읽는 열(코드 열·맞춘 열)의 머리 글로 본다."""
    if header.header_row != binding.header_row:
        return True
    return any(
        (m.model_field or m.column == binding.id_col)
        and (m.header or m.source != ColumnMap.Source.MIGRATED)  # 「이전」은 머리 글이 없다
        and m.header != header_text(header, m.column)
        for m in ColumnMap.objects.filter(kind=binding.kind, confirmed_at__isnull=False)
    )


@transaction.atomic
def drop_stale_proposals(headers: Mapping[str, SheetHeader]) -> None:
    """읽은 머리 줄(탭 → 머리 줄)과 어긋난 제안(탭이 없거나 머리 줄 번호·글이 바뀜)을 지운다."""
    for binding in SheetBinding.objects.filter(kind__in=KINDS, version=0):
        header = headers.get(binding.tab)
        maps = ColumnMap.objects.filter(kind=binding.kind, confirmed_at__isnull=True)
        if (
            header is None
            or header.header_row != binding.header_row
            or any(m.header != header_text(header, m.column) for m in maps)
        ):
            maps.delete()
            binding.delete()
    for binding in SheetBinding.objects.filter(kind__in=KINDS, version__gt=0):
        header = headers.get(binding.tab)
        if header is None:
            continue
        for m in ColumnMap.objects.filter(kind=binding.kind, confirmed_at__isnull=True):
            if m.header != header_text(header, m.column):
                m.delete()


def proposed() -> bool:
    """확인 전 제안이 남아 있는가."""
    return (
        SheetBinding.objects.filter(kind__in=KINDS, version=0).exists()
        or ColumnMap.objects.filter(kind__in=KINDS, confirmed_at__isnull=True).exists()
    )


@dataclass(frozen=True, slots=True)
class Wanted:
    """제안을 구할 탭 하나. `kind` 가 있으면 이미 확인한 맞춤의 빈 열만 구한다."""

    header: SheetHeader
    columns: tuple[str, ...]  # 열 글자
    kind: str = ""


def wanted(headers: Mapping[str, SheetHeader]) -> list[Wanted]:
    """맞춤도 제안도 없는 탭과, 확인한 맞춤에서 아직 한 번도 고르지 않은 열이 있는 탭."""
    bindings = list(SheetBinding.objects.all())
    taken = {b.kind for b in bindings}
    out: list[Wanted] = []
    for tab, header in headers.items():
        here = [b for b in bindings if b.tab == tab]
        if not here:
            columns = headed_columns(header)
            if columns and not taken >= set(KINDS):
                out.append(Wanted(header, tuple(columns)))
            continue
        for b in here:
            if b.kind not in KINDS or b.version == 0 or b.header_row != header.header_row:
                continue
            maps = ColumnMap.objects.filter(kind=b.kind)
            used = {m.column for m in maps} | {b.id_col}
            columns = [c for c in headed_columns(header) if c not in used]
            if columns and {f.name for f in FIELDS[b.kind]} - {m.model_field for m in maps}:
                out.append(Wanted(header, tuple(columns), b.kind))
    return out


@transaction.atomic
def propose(target: Wanted, kind: str, id_col: str, fields: Mapping[str, str]) -> int:
    """AI 의 답(`fields` 는 열 글자 → 모형 칸)을 제안으로 담는다. 담은 칸 수를 돌려준다.

    모형에 없는 종류·칸, 구하지 않은 열, 이미 쓰인 종류·칸은 버린다.
    """
    header = target.header
    if kind not in KINDS or (target.kind and kind != target.kind):
        return 0
    if not target.kind:
        if SheetBinding.objects.filter(kind=kind).exists():
            return 0
        if ColumnMap.objects.filter(kind=kind).exists():
            return 0
        SheetBinding.objects.create(
            kind=kind,
            tab=header.tab,
            id_col=id_col if id_col in target.columns else "",
            header_row=header.header_row,
        )
    known = {f.name for f in FIELDS[kind]}
    used = set(ColumnMap.objects.filter(kind=kind).values_list("model_field", flat=True))
    added = 0
    for column, name in fields.items():
        if column not in target.columns or name not in known or name in used:
            continue
        if not target.kind and column == id_col:
            continue
        ColumnMap.objects.create(
            kind=kind,
            column=column,
            header=header_text(header, column),
            model_field=name,
            source=ColumnMap.Source.AI,
        )
        used.add(name)
        added += 1
    return added


@dataclass(frozen=True, slots=True)
class Column:
    column: str
    header: str
    model_field: str  # 빈 글이면 맞추지 않음
    role: str = ""  # `ColumnMap.Role` 값, 추가 칸에만


@dataclass(frozen=True, slots=True)
class Choice:
    """관리자가 화면에서 고른 탭 하나의 맞춤."""

    tab: str
    kind: str
    header_row: int
    id_col: str
    columns: tuple[Column, ...]
    from_csv: bool = False


def _reads_the_same(choice: Choice) -> bool:
    """도우미가 읽는 것(탭·머리 줄·id 열·맞춘 열과 칸)이 확인된 맞춤과 같은가."""
    binding = SheetBinding.objects.filter(kind=choice.kind, version__gt=0).first()
    if binding is None:
        return False
    mapped = ColumnMap.objects.filter(kind=choice.kind, confirmed_at__isnull=False)
    return (binding.tab, binding.header_row, binding.id_col, binding.from_csv) == (
        choice.tab,
        choice.header_row,
        choice.id_col,
        choice.from_csv,
    ) and set(mapped.exclude(model_field="").values_list("column", "model_field")) == {
        (c.column, c.model_field) for c in choice.columns if c.model_field
    }


def _dropped(choices: list[Choice], shown: set[str]) -> bool:
    """이번에 고르지 않아 지워질 확인된 맞춤이 있는가."""
    kinds = {c.kind for c in choices}
    gone = SheetBinding.objects.filter(kind__in=set(KINDS) - kinds, tab__in=shown)
    return gone.filter(version__gt=0).exists()


def next_version(choices: list[Choice], shown: set[str]) -> int:
    """지금 확인하면 확인 뒤에 쓰일 판 — 도우미가 읽는 것이 바뀌면 다음 판, 아니면 지금 판."""
    current = version()
    if _dropped(choices, shown) or any(not _reads_the_same(c) for c in choices):
        return current + 1
    return current


def _one_at_a_time() -> None:
    """판을 올리는 확인끼리 한 줄로 세운다. 테넌트 줄을 잠그면 먼저 확인한 쪽이 커밋한 뒤에야 다음이
    판을 읽어 번호가 겹치지 않는다(맞춤이 아직 없어도 잠글 줄이 있다)."""
    Tenant.objects.select_for_update(no_key=True).get(pk=current_tenant().pk)


@transaction.atomic
def confirm(choices: list[Choice], shown: set[str], user: User) -> int:
    """고른 것을 확인된 맞춤으로 둔다. 확인 뒤의 판을 돌려준다.

    도우미가 읽는 것이 바뀐 종류만 판을 올린다 — 역할만 바꾼 확인은 판 그대로다.
    화면에 보인 탭(`shown`)에 있었지만 이번에 고르지 않은 종류의 맞춤·제안은 지운다.
    값 검사는 부르는 쪽이 한다. 고른 값이 담겨 있던 것과 같으면 출처와 `migrated_from` 을
    그대로 둔다.
    """
    _one_at_a_time()
    next_version, at = version() + 1, now()
    kinds = {c.kind for c in choices}
    gone = SheetBinding.objects.filter(kind__in=set(KINDS) - kinds, tab__in=shown)
    # 확인된 맞춤이 사라지면 남은 것의 판을 올려야 도우미가 다시 받는다.
    dropped = _dropped(choices, shown)
    ColumnMap.objects.filter(kind__in=list(gone.values_list("kind", flat=True))).delete()
    gone.delete()
    for choice in choices:
        before = {
            (m.column, m.model_field): (m.source, m.migrated_from)
            for m in ColumnMap.objects.filter(kind=choice.kind)
        }
        defaults: dict[str, object] = {
            "tab": choice.tab,
            "id_col": choice.id_col,
            "header_row": choice.header_row,
            "from_csv": choice.from_csv,
        }
        if dropped or not _reads_the_same(choice):
            defaults["version"] = next_version
        SheetBinding.objects.update_or_create(kind=choice.kind, defaults=defaults)
        ColumnMap.objects.filter(kind=choice.kind).delete()
        for c in choice.columns:
            source, migrated_from = before.get(
                (c.column, c.model_field), (ColumnMap.Source.ADMIN, "")
            )
            ColumnMap.objects.create(
                kind=choice.kind,
                column=c.column,
                header=c.header,
                model_field=c.model_field,
                role=c.role,
                migrated_from=migrated_from,
                source=source,
                confirmed_by=user,
                confirmed_at=at,
            )
    return version()


@dataclass(frozen=True, slots=True)
class Imported:
    added: list[str] = field(default_factory=list)  # 옮긴 종류
    kept: list[str] = field(default_factory=list)  # 이미 맞춤이 있어 손대지 않은 종류
    ignored: list[str] = field(default_factory=list)  # 모형에 없어 옮기지 않은 칸(`종류.칸`)


def _letter(kind: str, raw: str) -> str:
    letter = str(raw).upper()
    if not _COLUMN.fullmatch(letter):
        raise ValueError(f"{kind}: 열 글자가 아니다: {raw!r}")
    return letter


@transaction.atomic
def import_sheets(sheets: Mapping[str, SheetMap]) -> Imported:
    """도우미 설정의 `sheets` 를 확인된 맞춤(출처 「이전」)으로. 확인된 맞춤이 있는 종류는 덮지
    않고, 제안만 있는 종류는 제안을 지우고 옮긴다.

    공용 모형 종류는 모형에 있는 칸만 옮기고(거래처의 옛 칸은 추가 칸으로), 그 밖(DB 업무)은
    칸을 그대로 옮긴다.
    잘못된 값이면 `ValueError` — 아무것도 남기지 않는다.
    """
    _one_at_a_time()
    result = Imported()
    next_version, at = version() + 1, now()
    for kind, sheet in sheets.items():
        if (
            SheetBinding.objects.filter(kind=kind, version__gt=0).exists()
            or ColumnMap.objects.filter(kind=kind, confirmed_at__isnull=False).exists()
        ):
            result.kept.append(kind)
            continue
        SheetBinding.objects.filter(kind=kind).delete()
        ColumnMap.objects.filter(kind=kind).delete()
        if len(kind) > 32 or not sheet.tab or len(sheet.tab) > 100:
            raise ValueError(f"{kind}: 종류 키는 32자, 탭 이름은 1~100자")
        known = {f.name for f in FIELDS[kind]} if kind in FIELDS else None
        columns: dict[str, str] = {}  # 열 글자 → 칸
        for name, raw in sheet.columns.items():
            if kind == "customers" and name in OLD_COLUMNS:
                name = EXTRA_PREFIX + OLD_COLUMNS[name]
            elif known is not None and name not in known:
                result.ignored.append(f"{kind}.{name}")
                continue
            letter = _letter(kind, raw)
            if letter in columns:
                raise ValueError(f"{kind}: {letter}열에 칸이 둘이다({columns[letter]}, {name})")
            columns[letter] = name
        binding = SheetBinding.objects.create(
            kind=kind,
            tab=sheet.tab,
            id_col=_letter(kind, sheet.id_col),
            header_row=int(sheet.header_row),
            version=next_version,
        )
        ColumnMap.objects.bulk_create(
            ColumnMap(
                tenant=binding.tenant,
                kind=kind,
                column=letter,
                model_field=name,
                source=ColumnMap.Source.MIGRATED,
                confirmed_at=at,
            )
            for letter, name in columns.items()
        )
        result.added.append(kind)
    return result
