"""단가 확인: 단가가 빈 주문 줄과 단가 넣기.

확인 주문 줄엔 단가를 넣는다. 아직 집히지 않은 쓰기 일감이 그 줄을 싣고 있으면 거기에 싣고,
아니면 엑셀 줄의 단가 칸만 쓰는 일감을 도우미에게 보낸다(다음 사본에서 빠진다). 사본에 없는(지워진)
줄이면 도우미가 「엑셀에 줄 없음」 불일치로 돌려주고 화면에 남는다.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

from django.db import transaction

from connector import jobs, mapping, snapshots
from connector.models import Helper, Job
from intake import writes
from orders import flow, reference, services
from orders.catalog import short_customer_label
from orders.draft import number
from orders.ledger import (
    Row,
    needs_price,
    row_customer_label,
    row_customer_name,
    row_item_label,
    row_origin,
)
from orders.models import OrderLine

PURPOSE = "price"  # 단가 칸만 쓰는 일감의 표지(payload)
_PENDING = (Job.Status.OPEN, Job.Status.LEASED, Job.Status.WRITING)


class NotPriceable(ValueError):
    """단가 빈 줄 목록에 없는 id 이거나 엑셀에 같은 id 두 줄."""


def no_price_column() -> bool:
    """도우미가 쓸 「주문」 맞춤에 단가 열이 없다 — 넣어도 엑셀에 들어가지 않는다(#326)."""
    fields = mapping.confirmed_fields(services.SHEET)
    return fields is not None and "price" not in fields and Helper.objects.exists()


@dataclass(frozen=True)
class Item:
    id: str
    customer: str
    item: str
    qty: str
    sending: int | None  # 엑셀로 보내는 중인 단가
    origin: str
    list_price: int | None  # 단가표의 참고 단가
    typed: int | None  # 전에 넣었지만 엑셀에는 없는 단가 — 다시 물을 때 채워 둔다(#332)


def pending_jobs() -> list[Job]:
    """엑셀에 아직 안 쓴 단가 일감, 만든 차례."""
    pending = Job.objects.filter(kind=Job.Kind.WRITE, status__in=_PENDING)
    return list(pending.filter(payload__purpose=PURPOSE).order_by("created_at"))


def closed_by_hand(day: date) -> list[Job]:
    """그날 사람이 「직접 넣음」으로 닫은 단가 일감."""
    closed = Job.objects.filter(
        kind=Job.Kind.WRITE,
        status=Job.Status.CLOSED,
        payload__purpose=PURPOSE,
        result__manual=True,
        done_at__date=day,
    )
    return list(closed.order_by("done_at"))


def sending(jobs_: Sequence[Job] | None = None) -> dict[str, int]:
    """단가 일감이 싣고 있는 줄 id → 단가. `jobs_` 가 없으면 아직 안 쓴 것 모두."""
    out: dict[str, int] = {}
    for job in pending_jobs() if jobs_ is None else jobs_:
        for line in job.payload.get("lines", []):
            out[line["id"]] = int(line["cells"]["price"])
    return out


@dataclass(frozen=True)
class Unwritten:
    what: str  # 거래처 · 품목 수량(일감을 만들 때 적어 둔 것)
    price: int
    at: object  # 도우미가 보고한 시각


UNWRITTEN_SHOWN = 20


def unwritten() -> list[Unwritten]:
    """엑셀에서 줄을 찾지 못해 쓰지 않은 단가 일감(최근 것부터)."""
    rows = Job.objects.filter(
        kind=Job.Kind.WRITE, status=Job.Status.MISMATCH, payload__purpose=PURPOSE
    ).order_by("-done_at", "-created_at")[:UNWRITTEN_SHOWN]
    missing = [
        (job, set(job.result.get("missing") or [])) for job in rows if isinstance(job.result, dict)
    ]
    named = shown_whats([job for job, _ in missing])
    return [
        Unwritten(named.get(line["id"]) or "엑셀 줄", int(line["cells"]["price"]), job.done_at)
        for job, ids in missing
        for line in job.payload.get("lines", [])
        if line["id"] in ids
    ]


def items() -> list[Item]:
    ref = reference.current()
    sent = sending()
    typed = writes.hand_priced(services.SHEET)  # 손으로 넣은 단가 — 다음 사본까지 다시 묻지 않는다
    rows = [
        r for r in services.ledger_rows() if r.id in sent or (needs_price(r) and r.id not in typed)
    ]
    refs = [r.id for r in rows]
    typed_before = dict(OrderLine.objects.filter(ref__in=refs).values_list("ref", "price"))
    return [
        Item(
            id=r.id,
            customer=row_customer_label(ref, r),
            item=row_item_label(ref, r),
            qty=f"{number(r.qty)}{r.unit or ''}",
            sending=sent.get(r.id),
            origin=row_origin(r),
            list_price=product.price if (product := ref.product(r.code)) else None,
            typed=None if r.id in sent else typed_before.get(r.id),
        )
        for r in rows
    ]


@transaction.atomic
def set_price(line_id: str, price: int) -> None:
    if no_price_column():
        raise NotPriceable(line_id)
    rows, sheet = services.ledger()
    row = next((r for r in rows if r.id == line_id and needs_price(r)), None)
    if row is None:
        raise NotPriceable(line_id)
    if line_id in sheet and not snapshots.writable(services.SHEET, line_id):
        raise NotPriceable(line_id)
    line = OrderLine.objects.filter(ref=line_id).first()
    if line is not None:
        line.price = price
        line.save(update_fields=["price"])
    carried = line is not None and _refresh_open_writes(line)
    if line_id in sheet or not carried:  # 사본에 없는 줄은 도우미가 「엑셀에 줄 없음」으로
        cells = {"price": price}
        jobs.create(
            Job.Kind.WRITE,
            {
                "sheet": services.SHEET,
                "purpose": PURPOSE,
                "update_only": True,  # 엑셀에 없는 줄을 덧붙이지 않는다
                "lines": [{"id": line_id, "cells": cells}],
                "what": {line_id: _what(row)},  # 못 썼을 때 화면에 보일 이름(id 대신)
                "who": {line_id: row.customer_code},  # 화면에서 동명 구분 값을 붙일 거래처
            },
        )


def _what(row: Row) -> str:
    """일감에 적어 두는 글 — 일감은 보관 기한 뒤에도 남아 거래처는 이름만."""
    ref = reference.current()
    customer, item = row_customer_name(ref, row), row_item_label(ref, row)
    return f"{customer} · {item} {number(row.qty)}{row.unit or ''}"


def shown_whats(jobs_: Sequence[Job]) -> dict[str, str]:
    """줄 id → 화면에 보일 글. 적어 둔 글의 이름 자리에 동명 구분 값을 붙인다(#304)."""
    if not jobs_:
        return {}
    ref = reference.current()
    out: dict[str, str] = {}
    for job in jobs_:
        who = job.payload.get("who") or {}
        for line_id, what in (job.payload.get("what") or {}).items():
            c = ref.customer(who.get(line_id))
            if c and what.startswith(f"{c.name} · "):
                what = short_customer_label(ref, c) + what.removeprefix(c.name)
            out[line_id] = what
    return out


def _drops_price(job: Job) -> bool:
    """일감이 실은 옛 맞춤엔 단가 열이 없고 지금 맞춤엔 있다."""
    carried = job.payload.get("map")
    current = mapping.helper_sheets().get(services.SHEET)
    if not carried or not current:
        return False
    return "price" not in carried["columns"] and "price" in current["columns"]


def _refresh_open_writes(line: OrderLine) -> bool:
    """아직 집히지 않은 쓰기 일감이 이 줄을 싣고 있으면 새 단가로 싣는다. 실었으면 True."""
    carried = False
    for job in Job.objects.select_for_update().filter(kind=Job.Kind.WRITE, status=Job.Status.OPEN):
        lines = job.payload.get("lines", [])
        if job.payload.get("purpose") == PURPOSE or not any(x["id"] == line.ref for x in lines):
            continue
        if _drops_price(job):  # 합치면 단가만 빠진 채 완료된다 — 뒤에 단가 일감을 따로(#332)
            continue
        (fresh,) = flow.write_lines([line])  # 「있는 줄만」 규칙도 flow 한 곳에서
        job.payload["lines"] = [
            {**x, **fresh} if x["id"] == line.ref else x for x in lines
        ]  # 줄의 다른 표시는 그대로 둔다
        job.save(update_fields=["payload"])
        carried = True
    return carried
