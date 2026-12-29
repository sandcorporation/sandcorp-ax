"""도우미가 보낸 시트 사본을 받는다. 읽은 시각은 서버 시각, 같은 id 두 줄은 둘 다 불일치.

확인된 장부 맞춤이 있는 종류만 받고, 줄에서는 맞춘 칸만 남긴다.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from django.db import transaction
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.errors import InvalidArgs

from connector import cells, mapping
from connector.models import LedgerFile, Snapshot, SnapshotRow

MAX_ROWS = 50_000
MAX_BYTES = 5 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class Received:
    snapshot: Snapshot
    unchanged: bool
    mismatches: list[str]


# 사본을 받을 때 업무가 하는 일 — 위 앱이 등록한다.
_row_checks: list[Callable[[str, str, Mapping[str, Any]], str]] = []
_copy_hooks: list[Callable[[str, list[dict[str, Any]]], None]] = []


def on_row_check(hook: Callable[[str, str, Mapping[str, Any]], str]) -> None:
    """`hook(시트, 키, 값)` 이 낸 글이 그 줄을 거절하는 까닭이다. 빈 글이면 받는다."""
    _row_checks.append(hook)


def row_problem(sheet: str, key: str, values: Mapping[str, Any]) -> str:
    if not _row_checks:
        raise RuntimeError("올린 파일의 줄 검사가 등록되지 않았습니다")
    return next((p for check in _row_checks if (p := check(sheet, key, values))), "")


def on_copy(hook: Callable[[str, list[dict[str, Any]]], None]) -> None:
    _copy_hooks.append(hook)


def copied(sheet: str, rows: list[dict[str, Any]]) -> None:
    if not _copy_hooks:
        raise RuntimeError("사본을 받는 일이 등록되지 않았습니다")
    for hook in _copy_hooks:
        hook(sheet, rows)


def _rows(raw: object) -> list[tuple[int, str, dict[str, Any]]]:
    if not isinstance(raw, list) or len(raw) > MAX_ROWS:
        raise InvalidArgs(f"rows 는 {MAX_ROWS}줄 이하 목록이어야 한다")
    rows = []
    for item in raw:
        if not isinstance(item, dict) or not isinstance(item.get("values"), dict):
            raise InvalidArgs("줄마다 row·id·values 가 있어야 한다")
        key = str(cells.code(item.get("id") or "")).strip()
        rows.append((int(item["row"]), key, item["values"]))
    return rows


@transaction.atomic
def receive(
    sheet: str, digest: str, raw_rows: object | None, *, file: LedgerFile | None = None
) -> Received:
    """`raw_rows` 가 None 이면 해시만 보낸 것 — 마지막 사본과 같을 때만 읽은 시각을 새로 한다.

    `file` 이 있으면 올린 파일에서 만든 사본이다(읽은 시각은 올린 때). 없으면 도우미 사본.
    """
    mapped = mapping.confirmed_fields(sheet)
    if mapped is None:
        raise InvalidArgs(f"맞춤이 확인되지 않은 시트: {sheet}")
    if not digest or len(digest) > 64:
        raise InvalidArgs("digest 가 필요하다")
    snapshot = Snapshot.objects.select_for_update().filter(sheet=sheet).first()
    if raw_rows is None:
        if snapshot is None or snapshot.digest != digest:
            raise InvalidArgs("본문 없이 보낼 수 있는 것은 마지막 사본과 같은 해시뿐이다")
        snapshot.read_at = now()
        snapshot.source, snapshot.uploaded_by = Snapshot.Source.HELPER, None
        snapshot.save(update_fields=["read_at", "source", "uploaded_by"])
        return Received(snapshot, True, _mismatches(snapshot))
    rows = [
        (row, key, cells.normalize({n: v for n, v in sent.items() if n in mapped}))
        for row, key, sent in _rows(raw_rows)
    ]
    if snapshot is None:
        snapshot = Snapshot(sheet=sheet)
    snapshot.digest, snapshot.row_count = digest, len(rows)
    if file is None:
        snapshot.read_at, snapshot.uploaded_by = now(), None
        snapshot.source = Snapshot.Source.HELPER
    else:
        snapshot.read_at, snapshot.uploaded_by = file.uploaded_at, file.uploaded_by
        snapshot.source = Snapshot.Source.FILE
    snapshot.save()
    snapshot.rows.all().delete()
    counts = Counter(key for _, key, _ in rows if key)
    SnapshotRow.objects.bulk_create(
        SnapshotRow(
            snapshot=snapshot,
            tenant=snapshot.tenant,
            row=row,
            key=key,
            values=kept,
            mismatch=counts[key] > 1,
        )
        for row, key, kept in rows
    )
    clean = [kept | {"code": key} for _, key, kept in rows if key and counts[key] == 1]
    try:
        copied(sheet, clean)
    except (KeyError, TypeError, ValueError) as e:  # 필요한 칸이 빠진 줄
        raise InvalidArgs(f"{sheet} 줄에 빠진 칸이 있다: {e}") from e
    return Received(snapshot, False, _mismatches(snapshot))


def _mismatches(snapshot: Snapshot) -> list[str]:
    keys = snapshot.rows.filter(mismatch=True).values_list("key", flat=True)
    return sorted(set(keys))


def writable(sheet: str, key: str) -> bool:
    """그 id 로 써도 되는가 — 마지막 사본에 같은 id 두 줄이 있으면 쓰지 않는다."""
    return not SnapshotRow.objects.filter(snapshot__sheet=sheet, key=key, mismatch=True).exists()


def mismatches(sheet: str) -> set[str]:
    """그 시트 마지막 사본에서 같은 id 두 줄 이상인 id 들."""
    keys = SnapshotRow.objects.filter(snapshot__sheet=sheet, mismatch=True)
    return set(keys.values_list("key", flat=True))


def last_read() -> Snapshot | None:
    return Snapshot.objects.order_by("-read_at").first()


def mismatch_count() -> int:
    return SnapshotRow.objects.filter(mismatch=True).count()


def rows(sheet: str) -> list[tuple[str, dict[str, Any]]]:
    """문맥 테넌트의 그 시트 마지막 사본에서 id 가 있는 줄(키, 값)들, 줄 차례대로."""
    return list(
        SnapshotRow.objects.filter(snapshot__sheet=sheet)
        .exclude(key="")
        .order_by("row")
        .values_list("key", "values")
    )


def unkeyed_file_rows(sheet: str) -> list[tuple[int, dict[str, Any]]]:
    """파일 사본에서 id 가 없는 줄(줄 pk, 값). 도우미 사본이면 없다."""
    found = SnapshotRow.objects.filter(
        snapshot__sheet=sheet, snapshot__source=Snapshot.Source.FILE, key=""
    )
    return list(found.order_by("row").values_list("pk", "values"))


def values(sheet: str, keys: list[str]) -> dict[str, dict[str, Any]]:
    """그 시트 마지막 사본에서 키별 줄 값(같은 키 두 줄이면 앞 줄)."""
    out: dict[str, dict[str, Any]] = {}
    found = SnapshotRow.objects.filter(snapshot__sheet=sheet, key__in=keys).order_by("-row")
    for key, v in found.values_list("key", "values"):
        out[key] = v
    return out
