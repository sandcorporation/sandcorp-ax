"""출력 틀: 묶음 고르기, 출력(실린 줄 남김·출력 시각을 원장에), 출력 뒤 바뀐 표시.

무엇을 어떤 묶음으로 출력하는지(줄·묶음 이름·화면)는 흐름이 정한다.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from datetime import date
from typing import Any

from django.contrib.auth.models import AbstractBaseUser
from sandcorp_kit.core.clock import now

from intake.models import LedgerEntry, PrintMark, Printout


def groups() -> dict[str, str]:
    """항목 id → 고른 묶음(고른 것만)."""
    return dict(PrintMark.objects.exclude(group="").values_list("item_id", "group"))


def drivers() -> dict[str, str]:
    """항목 id → 화면에서 넣은 기사 이름(넣은 것만)."""
    return dict(PrintMark.objects.exclude(driver="").values_list("item_id", "driver"))


def set_drivers(flow: str, day: date, changed: Mapping[str, str], by: AbstractBaseUser) -> None:
    """기사 넣기(바뀐 것만 넘긴다). 빈 값은 넣은 이름을 지운다. 원장에 한 줄."""
    for item_id, driver in changed.items():
        PrintMark.objects.update_or_create(item_id=item_id, defaults={"driver": driver})
    if changed:
        LedgerEntry.objects.create(
            action=LedgerEntry.Action.DRIVER,
            actor_id=by.pk,
            data={"flow": flow, "day": day.isoformat(), "drivers": dict(changed)},
        )


def printed(ids: Iterable[str]) -> set[str]:
    """출력된 적 있는 항목 id."""
    marks = PrintMark.objects.filter(item_id__in=list(ids), printed_at__isnull=False)
    return set(marks.values_list("item_id", flat=True))


def changes(ids: Iterable[str]) -> dict[str, str]:
    """출력 뒤 바뀐 표시가 남은 항목 id → 그 내용."""
    marks = PrintMark.objects.filter(item_id__in=list(ids)).exclude(changed="")
    return dict(marks.values_list("item_id", "changed"))


def mark_changed(item_id: str, text: str) -> None:
    """출력한 항목이 바뀌었다 — 다음 출력 때까지 표시가 남는다."""
    PrintMark.objects.update_or_create(item_id=item_id, defaults={"changed": text[:200]})


def set_groups(flow: str, day: date, changed: Mapping[str, str], by: AbstractBaseUser) -> None:
    """묶음 고르기(바뀐 것만 넘긴다). 원장에 한 줄."""
    for item_id, group in changed.items():
        PrintMark.objects.update_or_create(item_id=item_id, defaults={"group": group})
    if changed:
        LedgerEntry.objects.create(
            action=LedgerEntry.Action.GROUPED,
            actor_id=by.pk,
            data={"flow": flow, "day": day.isoformat(), "groups": dict(changed)},
        )


def print_group(
    flow: str,
    day: date,
    group: str,
    ids: Sequence[str],
    rows: list[dict[str, Any]],
    by: AbstractBaseUser,
) -> Printout:
    """출력: 실린 줄을 남기고, 출력 표시·「출력 뒤 바뀜」 지우기, 출력 시각을 원장에."""
    at = now()
    printout = Printout.objects.create(
        flow=flow, day=day, group=group, at=at, by_id=by.pk, rows=rows
    )
    for item_id in ids:
        PrintMark.objects.update_or_create(
            item_id=item_id, defaults={"printed_at": at, "changed": ""}
        )
    LedgerEntry.objects.create(
        at=at,
        action=LedgerEntry.Action.PRINTED,
        actor_id=by.pk,
        data={
            "flow": flow,
            "day": day.isoformat(),
            "group": group,
            "printout": printout.pk,
            "lines": list(ids),
        },
    )
    return printout


def of_day(flow: str, day: date) -> list[Printout]:
    return list(Printout.objects.filter(flow=flow, day=day))


def earlier(printout: Printout) -> Sequence[Printout]:
    """같은 날·묶음의 앞선 출력(최근 것부터)."""
    return list(
        Printout.objects.filter(
            flow=printout.flow, day=printout.day, group=printout.group, at__lt=printout.at
        )
    )
