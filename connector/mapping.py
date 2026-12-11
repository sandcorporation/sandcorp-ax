"""장부 맞춤(`SheetBinding`·`ColumnMap`): 확인된 것 읽기(도우미가 받는 꼴 포함)와,
도우미 설정의 `sheets` 옮기기."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TypedDict

from django.db import transaction
from django.db.models import Max
from sandcorp_kit.core.clock import now

from axhelper.excel import SheetMap
from connector.common_model import FIELDS
from connector.models import ColumnMap, SheetBinding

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
    """도우미 설정의 `sheets` 를 확인된 맞춤(출처 「이전」)으로. 맞춤이 있는 종류는 덮지 않는다.

    공용 모형 종류는 모형에 있는 칸만 옮기고, 그 밖(DB 업무)은 칸을 그대로 옮긴다.
    잘못된 값이면 `ValueError` — 아무것도 남기지 않는다.
    """
    result = Imported()
    next_version, at = version() + 1, now()
    for kind, sheet in sheets.items():
        if (
            SheetBinding.objects.filter(kind=kind).exists()
            or ColumnMap.objects.filter(kind=kind).exists()
        ):
            result.kept.append(kind)
            continue
        if len(kind) > 32 or not sheet.tab or len(sheet.tab) > 100:
            raise ValueError(f"{kind}: 종류 키는 32자, 탭 이름은 1~100자")
        known = {f.name for f in FIELDS[kind]} if kind in FIELDS else None
        columns: dict[str, str] = {}  # 열 글자 → 칸
        for name, raw in sheet.columns.items():
            if known is not None and name not in known:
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
