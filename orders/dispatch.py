"""배차표: 배송일·회차(오전·오후)별. 엑셀 주문장부 기준, 아직 안 쓰인 확인 주문은 표시해 함께."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

from django.contrib.auth.models import AbstractBaseUser
from django.db import transaction

from intake import printing
from intake.models import Printout
from orders import parser, reference, services

FLOW = "orders"
ROUNDS: tuple[str, ...] = ("오전", "오후")
UNSET = ""
DRIVER_MAX = 40


class NotARound(ValueError):
    pass


class NotOnBoard(LookupError):
    """그날 배차표에 없는 줄(다른 날·다른 테넌트 줄 id)."""


class NothingToLoad(ValueError):
    """그 회차에 실을 주문(취소 아닌 줄)이 없다 — 출력하지 않는다."""


def round_of(row: parser.Row, picks: Mapping[str, str]) -> str:
    """고른 회차가 있으면 그것, 없으면 엑셀 사본의 회차 칸(오전·오후일 때만)."""
    picked = picks.get(row.id, UNSET)
    if picked:
        return picked
    return row.seq if row.seq in ROUNDS else UNSET


def picks() -> dict[str, str]:
    return printing.groups()


@dataclass(frozen=True)
class Line:
    row: parser.DispatchRow
    round: str
    unwritten: bool
    pending: bool = False  # 앱에서 고쳤고 엑셀엔 아직 — 앱 값을 보인다
    driver: str = ""


@dataclass
class Board:
    day: date
    lines: list[Line] = field(default_factory=list)
    printouts: list[Printout] = field(default_factory=list)

    def of(self, round_: str) -> list[Line]:
        return [x for x in self.lines if x.round == round_]

    def sections(self) -> list[tuple[str, list[Line], list[Printout]]]:
        out = [(r, self.of(r), [p for p in self.printouts if p.group == r]) for r in ROUNDS]
        return [*out, (UNSET, self.of(UNSET), [])]


def _day(text: str) -> date | None:
    """엑셀 배송일 칸 — 날짜(YYYY-MM-DD)로 읽히지 않는 글(`4/15`·`내일`)은 None."""
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def next_day(today: date) -> date:
    """다음 배송 회차 날짜: 오늘부터 배송일이 잡힌 (취소 아닌) 주문 중 가장 이른 날, 없으면 내일.

    배송일이 날짜로 읽히지 않는 줄은 건너뛴다.
    """
    days = [
        day
        for r in services.ledger_rows()
        if r.status != parser.CANCELLED and not r.shipped
        for day in [_day(r.delivery_date)]
        if day is not None and day >= today
    ]
    return min(days, default=today + timedelta(days=1))


def board(day: date) -> Board:
    rows, sheet = services.ledger(twins=True)
    pending = services.unsynced(rows, sheet)
    chosen = picks()
    named = printing.drivers()
    lines = [
        Line(
            d,
            round_of(parser.Row(id=d["id"], received_at="", seq=d["seq"]), chosen),
            d["id"] not in sheet,
            d["id"] in pending,
            named.get(d["id"]) or d["driver"],
        )
        for d in parser.dispatch_rows(reference.current(), rows, day.isoformat())
    ]
    return Board(day, lines, printing.of_day(FLOW, day))


@transaction.atomic
def choose(day: date, choices: Mapping[str, str], by: AbstractBaseUser) -> int:
    """회차 고르기. 그날 배차표에 실린 줄만, 바뀐 것만 남긴다. 돌려주는 값은 바뀐 줄 수."""
    current = {x.row["id"]: x.round for x in board(day).lines}
    changed: dict[str, str] = {}
    for line_id, value in choices.items():
        if value not in (*ROUNDS, UNSET):
            raise NotARound(value)
        if line_id in current and current[line_id] != value:
            changed[line_id] = value
    printing.set_groups(FLOW, day, changed, by)
    return len(changed)


@transaction.atomic
def name_drivers(day: date, names: Mapping[str, str], by: AbstractBaseUser) -> int:
    """기사 넣기(자유 글). 그날 배차표에 없는 줄이 하나라도 있으면 NotOnBoard. 바뀐 줄 수."""
    current = {x.row["id"]: x.driver for x in board(day).lines}
    changed: dict[str, str] = {}
    for line_id, raw in names.items():
        if line_id not in current:
            raise NotOnBoard(line_id)
        value = " ".join(raw.split())[:DRIVER_MAX]
        if current[line_id] != value:
            changed[line_id] = value
    printing.set_drivers(FLOW, day, changed, by)
    return len(changed)


@transaction.atomic
def print_round(day: date, round_: str, by: AbstractBaseUser) -> Printout:
    """출력: 실린 줄에 출력 표시, 「출력 뒤 변경」 표시를 지우고 출력 시각을 원장에."""
    if round_ not in ROUNDS:
        raise NotARound(round_)
    lines = board(day).of(round_)
    if not any(not x.row["cancelled"] for x in lines):
        raise NothingToLoad(round_)
    ids = [x.row["id"] for x in lines]
    rows: list[dict[str, Any]] = [
        {**x.row, "driver": x.driver, "unwritten": x.unwritten, "pending": x.pending} for x in lines
    ]
    return printing.print_group(FLOW, day, round_, ids, rows, by)


def earlier(printout: Printout) -> Sequence[Printout]:
    """같은 배송일·회차의 앞선 출력(최근 것부터)."""
    return printing.earlier(printout)
