"""배차표: 배송일·회차(오전·오후)별. 엑셀 주문장부 기준, 아직 안 쓰인 확인 주문은 표시해 함께."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from django.contrib.auth.models import AbstractBaseUser
from django.db import transaction
from sandcorp_kit.core.clock import now

from orders import parser, reference, services
from orders.models import DispatchMark, LedgerEntry, OrderLine, Printout

ROUNDS: tuple[str, ...] = tuple(DispatchMark.Round.values)
UNSET = ""


class NotARound(ValueError):
    pass


def round_of(row: parser.Row, picks: Mapping[str, str]) -> str:
    """고른 회차가 있으면 그것, 없으면 엑셀 사본의 회차 칸(오전·오후일 때만)."""
    picked = picks.get(row.id, UNSET)
    if picked:
        return picked
    return row.seq if row.seq in ROUNDS else UNSET


def picks() -> dict[str, str]:
    return dict(DispatchMark.objects.exclude(round=UNSET).values_list("line_id", "round"))


@dataclass(frozen=True)
class Line:
    row: parser.DispatchRow
    round: str
    unwritten: bool


@dataclass
class Board:
    day: date
    lines: list[Line] = field(default_factory=list)
    printouts: list[Printout] = field(default_factory=list)

    def of(self, round_: str) -> list[Line]:
        return [x for x in self.lines if x.round == round_]

    def sections(self) -> list[tuple[str, list[Line], list[Printout]]]:
        out = [(r, self.of(r), [p for p in self.printouts if p.round == r]) for r in ROUNDS]
        return [*out, (UNSET, self.of(UNSET), [])]


def board(day: date) -> Board:
    rows, sheet = services.ledger()
    chosen = picks()
    by_id = {r.id: r for r in rows}
    lines = [
        Line(d, round_of(by_id[d["id"]], chosen), d["id"] not in sheet)
        for d in parser.dispatch_rows(reference.current(), rows, day.isoformat())
    ]
    return Board(day, lines, list(Printout.objects.filter(day=day)))


@transaction.atomic
def choose(day: date, choices: Mapping[str, str], by: AbstractBaseUser) -> int:
    """회차 고르기. 그날 배차표에 실린 줄만, 바뀐 것만 남긴다. 돌려주는 값은 바뀐 줄 수."""
    current = {x.row["id"]: x.round for x in board(day).lines}
    changed: dict[str, str] = {}
    for line_id, value in choices.items():
        if value not in (*ROUNDS, UNSET):
            raise NotARound(value)
        if line_id in current and current[line_id] != value:
            DispatchMark.objects.update_or_create(line_id=line_id, defaults={"round": value})
            changed[line_id] = value
    if changed:
        LedgerEntry.objects.create(
            action=LedgerEntry.Action.ROUND_SET,
            actor_id=by.pk,
            data={"day": day.isoformat(), "rounds": changed},
        )
    return len(changed)


@transaction.atomic
def print_round(day: date, round_: str, by: AbstractBaseUser) -> Printout:
    """출력: 실린 줄에 출력 표시, 「출력 뒤 변경」 표시를 지우고 출력 시각을 원장에."""
    if round_ not in ROUNDS:
        raise NotARound(round_)
    at = now()
    lines = board(day).of(round_)
    ids = [x.row["id"] for x in lines]
    rows: list[dict[str, Any]] = [{**x.row, "unwritten": x.unwritten} for x in lines]
    printout = Printout.objects.create(day=day, round=round_, at=at, by_id=by.pk, rows=rows)
    for line_id in ids:
        DispatchMark.objects.update_or_create(line_id=line_id, defaults={"printed_at": at})
    OrderLine.objects.filter(pk__in=ids).update(printed=True, alert="")
    LedgerEntry.objects.create(
        at=at,
        action=LedgerEntry.Action.DISPATCH_PRINTED,
        actor_id=by.pk,
        data={"day": day.isoformat(), "round": round_, "printout": printout.pk, "lines": ids},
    )
    return printout


def earlier(printout: Printout) -> Sequence[Printout]:
    """같은 배송일·회차의 앞선 출력(최근 것부터)."""
    return list(Printout.objects.filter(day=printout.day, round=printout.round, at__lt=printout.at))
