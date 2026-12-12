"""머리 줄 읽기: `header` 일감을 만들고, 도우미가 보고한 탭별 머리 줄을 `SheetHeader` 에 둔다."""

from __future__ import annotations

from typing import TypedDict

from sandcorp_kit.core.clock import now
from sandcorp_kit.core.errors import InvalidArgs

from axhelper.excel import MAX_COLUMNS, MAX_HEADER_TEXT, MAX_TABS
from connector import jobs
from connector.models import Job, SheetHeader


class Header(TypedDict):
    tab: str
    header_row: int
    values: list[str]


def request(tab: str | None = None, header_row: int | None = None) -> Job:
    """도우미에게 머리 줄을 읽게 하는 일감. 인자가 없으면 모든 탭(번호는 맞춤의 것, 없으면 도우미가
    고른다), 탭과 번호를 주면 그 탭의 그 줄만 다시 읽는다."""
    if tab is None and header_row is None:
        return jobs.create(Job.Kind.HEADER)
    if not tab or header_row is None or header_row < 1:
        raise InvalidArgs("탭과 1 이상의 머리 줄 번호를 함께 준다")
    return jobs.create(Job.Kind.HEADER, {"tab": tab, "header_row": header_row})


def _header(item: object) -> Header:
    if isinstance(item, dict):
        tab, row, values = item.get("tab"), item.get("header_row"), item.get("values")
        if (
            isinstance(tab, str)
            and 0 < len(tab) <= 100
            and isinstance(row, int)
            and row >= 1
            and isinstance(values, list)
            and len(values) <= MAX_COLUMNS
            and all(isinstance(v, str) and len(v) <= MAX_HEADER_TEXT for v in values)
        ):
            return Header(tab=tab, header_row=row, values=values)
    raise InvalidArgs("머리 줄마다 tab·header_row·values(글 목록)가 있어야 한다")


def follow(job: Job) -> None:
    """끝난 `header` 일감의 결과를 담는다. 모든 탭을 읽은 결과면 없어진 탭의 머리 줄은 지운다."""
    if job.status != Job.Status.DONE:
        return
    raw = job.result.get("headers")
    if not isinstance(raw, list) or len(raw) > MAX_TABS:
        raise InvalidArgs(f"headers 는 {MAX_TABS}개 이하 목록이어야 한다")
    read = [_header(item) for item in raw]
    at = now()
    for h in read:
        SheetHeader.objects.update_or_create(
            tab=h["tab"],
            defaults={
                "header_row": h["header_row"],
                "values": h["values"],
                "read_at": at,
                "file": None,
            },
        )
    if "tab" not in job.payload:
        SheetHeader.objects.exclude(tab__in=[h["tab"] for h in read]).delete()
