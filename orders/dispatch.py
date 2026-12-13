"""배차표: 배송일·회차(오전·오후)별. 엑셀 주문장부 기준, 아직 안 쓰인 확인 주문은 표시해 함께."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any, TypedDict

from django.contrib.auth.models import AbstractBaseUser
from django.db import transaction

from connector import writes
from intake import printing
from intake.models import Printout
from orders import reference, services
from orders.catalog import Reference, apart
from orders.draft import as_float, tidy
from orders.ledger import CANCELLED, Row, row_item_label

FLOW = "orders"
ROUNDS: tuple[str, ...] = ("오전", "오후")
UNSET = ""
DRIVER_MAX = 40


class NotARound(ValueError):
    pass


class NothingToLoad(ValueError):
    """그 회차에 실을 주문(취소 아닌 줄)이 없다 — 출력하지 않는다."""


class DispatchRow(TypedDict):
    id: str
    date: str
    driver: str
    seq: str
    customer: str
    twin: str  # 동명 구분 값
    apart: str  # 동명일 때만: 이름 뒤에 붙이는 「 · 구분 값 · 전화」
    phone: str
    item: str
    qty: str
    note: str
    alert: str
    cancelled: bool
    duplicated: bool  # 엑셀에 같은 id 두 줄


def dispatch_rows(ref: Reference, ledger: Sequence[Row], day: str) -> list[DispatchRow]:
    """배송일별, 취소 제외(인쇄 뒤 취소된 줄은 남겨 표시)."""
    out: list[DispatchRow] = []
    for r in ledger:
        if r.delivery_date != day or (r.status == CANCELLED and not r.printed):
            continue
        c = ref.customer(r.customer_code)
        out.append(
            {
                "id": r.id,
                "date": r.delivery_date,
                "driver": r.driver or "",
                "seq": r.seq or "",
                "customer": c.name if c else r.customer_name,
                "twin": ref.twin(c),
                "apart": apart(ref, c),
                "phone": c.phone if c else "",
                "item": row_item_label(ref, r),
                "qty": f"{tidy(r.qty)}{r.unit or ''}",
                "note": " / ".join(x for x in (r.note, r.check) if x),
                "alert": r.alert or "",
                "cancelled": r.status == CANCELLED,
                "duplicated": r.mismatch,
            }
        )

    def order(row: DispatchRow) -> tuple[str, float]:
        return (row["driver"] or "힣", as_float(row["seq"]) or 999)

    return sorted(out, key=order)


def round_of(row: Row, picks: Mapping[str, str]) -> str:
    """고른 회차가 있으면 그것, 없으면 엑셀 사본의 회차 칸(오전·오후일 때만)."""
    picked = picks.get(row.id, UNSET)
    if picked:
        return picked
    return row.seq if row.seq in ROUNDS else UNSET


def picks() -> dict[str, str]:
    return printing.groups()


@dataclass(frozen=True)
class Line:
    row: DispatchRow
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
        if r.status != CANCELLED and not r.shipped
        for day in [_day(r.delivery_date)]
        if day is not None and day >= today
    ]
    return min(days, default=today + timedelta(days=1))


def board(day: date) -> Board:
    rows, sheet = services.ledger(twins=True)
    pending = {r.id for r in rows if r.unsynced}
    by_hand = writes.manual_lines()
    chosen = picks()
    named = printing.drivers()
    lines = [
        Line(
            d,
            round_of(Row(id=d["id"], received_at="", seq=d["seq"]), chosen),
            d["id"] not in sheet and d["id"] not in by_hand,
            d["id"] in pending,
            named.get(d["id"]) or d["driver"],
        )
        for d in dispatch_rows(reference.current(), rows, day.isoformat())
    ]
    return Board(day, lines, printing.of_day(FLOW, day))


@dataclass(frozen=True)
class Saved:
    """저장한 것. `moved` 는 회차가 바뀐 줄 id → 새 회차, `missing` 은 그 사이 배차표에서 빠져
    저장하지 않은 줄 id."""

    moved: dict[str, str]
    drivers: int
    missing: list[str]


@transaction.atomic
def save(
    day: date, choices: Mapping[str, str], names: Mapping[str, str], by: AbstractBaseUser
) -> Saved:
    """회차 고르기·기사 넣기(자유 글). 그날 배차표에 실린 줄만, 바뀐 것만 남긴다. 배차표에서 빠진
    줄(다른 날로 옮겼거나 엑셀에서 지워짐)은 그 줄만 건너뛰고 `missing` 으로 알린다."""
    lines = board(day).lines
    current = {x.row["id"]: x for x in lines}
    moved: dict[str, str] = {}
    missing: list[str] = []
    for line_id, value in choices.items():
        if value not in (*ROUNDS, UNSET):
            raise NotARound(value)
        if line_id not in current:
            missing.append(line_id)
        elif current[line_id].round != value:
            moved[line_id] = value
    printing.set_groups(FLOW, day, moved, by)
    named: dict[str, str] = {}
    for line_id, raw in names.items():
        if line_id not in current:
            if line_id not in missing:
                missing.append(line_id)
            continue
        value = " ".join(raw.split())[:DRIVER_MAX]
        if current[line_id].driver != value:
            named[line_id] = value
    printing.set_drivers(FLOW, day, named, by)
    return Saved(moved, len(named), missing)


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
