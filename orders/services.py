"""확인함의 일: 붙여넣기 → 건별 초안 → 확인(또는 넘김) → 원장."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from statistics import median
from typing import Any

from django.contrib.auth.models import AbstractBaseUser
from django.db import transaction
from django.utils import timezone
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.ids import new_ulid

from orders import parser, reference
from orders.models import LedgerEntry, Message, OrderLine, Paste


def _who(user: AbstractBaseUser) -> str:
    return user.get_username()


def ledger_rows() -> list[parser.Row]:
    """해석기 장부: 문맥 테넌트의 확인한 주문 줄."""
    return [
        parser.Row(
            id=x.id,
            received_at=x.received_on.isoformat(),
            at=x.at,
            by=x.by,
            source=x.source,
            customer_name=x.customer_name,
            customer_code=x.customer_code,
            item_raw=x.item_raw,
            code=x.code,
            qty=parser.number(x.qty),
            unit=x.unit,
            price=x.price,
            delivery_date=x.delivery_on.isoformat() if x.delivery_on else "",
            status=x.status,
            check=x.asked,
            note=x.note,
            printed=x.printed,
            alert=x.alert,
        )
        for x in OrderLine.objects.all()
    ]


def drafts(paste: Paste) -> list[parser.Draft]:
    """붙여넣은 글을 메시지별로 나눠 문맥 테넌트의 기준 자료로 초안을 만든다."""
    ref, rows = reference.current(), ledger_rows()
    today = timezone.localdate(paste.pasted_at).isoformat()
    return [
        parser.parse(ref, part, today=today, ledger=rows) for part in parser.split_paste(paste.text)
    ]


@transaction.atomic
def receive_paste(text: str, by: AbstractBaseUser) -> Paste:
    paste = Paste.objects.create(text=text, pasted_by_id=by.pk)
    made = drafts(paste)
    for i, draft in enumerate(made):
        Message.objects.create(
            paste=paste, position=i, text=draft.original, draft=parser.draft_to_dict(draft)
        )
    LedgerEntry.objects.create(
        at=paste.pasted_at,
        action=LedgerEntry.Action.PASTED,
        actor_id=by.pk,
        paste=paste,
        data={"chars": len(text), "messages": len(made)},
    )
    return paste


# ── 확인 ─────────────────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class LineEdit:
    code: str | None
    qty: parser.Number | None
    unit: str | None


@dataclass(frozen=True)
class Edits:
    """확인함에서 사람이 고른·고친 값."""

    kind: parser.Kind
    customer: str | None
    lines: list[LineEdit]
    delivery_date: str
    note: str
    selected_links: list[str]
    dup_ok: dict[int, list[str]]


class AlreadyDecided(Exception):
    pass


def current_draft(message: Message) -> parser.Draft:
    """저장한 초안에 지금의 장부(확인한 주문)을 다시 맞춘다."""
    ref, rows = reference.current(), ledger_rows()
    draft = parser.draft_from_dict(message.draft)
    if draft.ref_past:
        draft.past_orders = parser.past_orders(ref, draft, rows)
    return parser.refresh_links(ref, draft, rows)


def apply_edits(draft: parser.Draft, edits: Edits) -> parser.Draft:
    ref, rows = reference.current(), ledger_rows()
    if edits.kind != draft.kind:
        parser.set_kind(ref, draft, edits.kind, rows)
    if edits.customer != draft.customer.code:
        parser.set_customer(ref, draft, edits.customer, rows)
    for i, edit in enumerate(edits.lines):
        if i >= len(draft.lines):
            draft.lines.append(parser.Line())
        line = draft.lines[i]
        if edit.code != line.code:
            line.code = edit.code
            if line.qty_raw is not None:
                parser.apply_unit(ref, line, draft)
        line.qty, line.unit = edit.qty, edit.unit or None
        line.dup_ok = edits.dup_ok.get(i, [])
    if edits.lines:
        draft.lines = draft.lines[: len(edits.lines)]
    draft.delivery_date = edits.delivery_date
    draft.note = edits.note
    draft.selected_links = edits.selected_links
    return draft


def _to_date(ymd: str) -> date | None:
    return date.fromisoformat(ymd) if ymd else None


def _save(row: parser.Row, message: Message) -> OrderLine:
    fields: dict[str, Any] = {
        "received_on": date.fromisoformat(row.received_at),
        "at": row.at,
        "source": row.source,
        "by": row.by,
        "customer_code": row.customer_code or "",
        "customer_name": row.customer_name,
        "item_raw": row.item_raw[:500],
        "code": row.code or "",
        "qty": Decimal(str(row.qty)),
        "unit": row.unit,
        "price": row.price,
        "delivery_on": _to_date(row.delivery_date),
        "status": row.status,
        "note": row.note[:500],
        "asked": row.check[:1000],
        "printed": row.printed,
        "alert": row.alert,
    }
    line, _ = OrderLine.objects.update_or_create(
        id=row.id, defaults=fields, create_defaults={**fields, "message": message}
    )
    return line


@transaction.atomic
def confirm(message_id: str, edits: Edits, by: AbstractBaseUser) -> list[str]:
    """확인: 빈 칸이 있으면 `parser.MissingFields`. 돌려주는 값은 한 일 목록."""
    message = Message.objects.select_for_update().get(pk=message_id)
    if message.state not in Message.OPEN:
        raise AlreadyDecided(message.state)
    ref, rows = reference.current(), ledger_rows()
    draft = apply_edits(current_draft(message), edits)
    message.draft = parser.draft_to_dict(draft)
    result = parser.confirm(ref, draft, parser.State(ledger=rows), by=_who(by))
    added: list[str] = []
    for row in result.added:
        row.id = new_ulid()
        added.append(_save(row, message).id)
    for row in result.changed:
        _save(row, message)
    message.state, message.decided_at, message.decided_by_id = (
        Message.State.CONFIRMED,
        now(),
        by.pk,
    )
    message.save()
    LedgerEntry.objects.create(
        at=message.decided_at,
        action=LedgerEntry.Action.CONFIRMED,
        actor_id=by.pk,
        paste_id=message.paste_id,
        message=message,
        data={
            "kind": draft.kind,
            "added": added,
            "changed": [r.id for r in result.changed],
            "done": result.done,
            "handoffs": [{"to": h.to, "reason": h.reason} for h in result.state.handoffs],
        },
    )
    return result.done


def _step(
    message_id: str,
    by: AbstractBaseUser,
    *,
    from_: tuple[str, ...],
    to: str,
    action: str,
) -> None:
    message = Message.objects.select_for_update().get(pk=message_id)
    if message.state not in from_:
        raise AlreadyDecided(message.state)
    decided = to in (Message.State.CONFIRMED, Message.State.SKIPPED)
    message.state = to
    message.decided_at, message.decided_by_id = (now(), by.pk) if decided else (None, None)
    message.save()
    LedgerEntry.objects.create(
        action=action, actor_id=by.pk, paste_id=message.paste_id, message=message
    )


@transaction.atomic
def skip(message_id: str, by: AbstractBaseUser) -> None:
    """버림 — 확인함에서 빠지고 묶음의 「버림 n」에서 되살릴 수 있다."""
    _step(
        message_id,
        by,
        from_=Message.OPEN,
        to=Message.State.SKIPPED,
        action=LedgerEntry.Action.SKIPPED,
    )


@transaction.atomic
def hold(message_id: str, by: AbstractBaseUser) -> None:
    """보류 — 확인함에 남아 나중에 확인한다."""
    _step(
        message_id,
        by,
        from_=(Message.State.PENDING,),
        to=Message.State.HELD,
        action=LedgerEntry.Action.HELD,
    )


@transaction.atomic
def restore(message_id: str, by: AbstractBaseUser) -> None:
    """버린 건을 확인함으로 되살린다."""
    _step(
        message_id,
        by,
        from_=(Message.State.SKIPPED,),
        to=Message.State.PENDING,
        action=LedgerEntry.Action.RESTORED,
    )


# ── 건당 확인 시간 ───────────────────────────────────────────────────────────────────────


def seconds_per_message(paste: Paste) -> float | None:
    """(붙여넣기 ~ 마지막 확인) ÷ 확인한 건수, 원장 시각으로.

    버린 건은 세지 않고, 보류했던 건은 확인된 시점에 센다. 아직 남은 건이 있으면 None.
    """
    messages = list(paste.messages.exclude(state=Message.State.SKIPPED))
    if not messages or any(m.state != Message.State.CONFIRMED for m in messages):
        return None
    pasted = LedgerEntry.objects.filter(paste=paste, action=LedgerEntry.Action.PASTED).first()
    last = (
        LedgerEntry.objects.filter(
            paste=paste, action=LedgerEntry.Action.CONFIRMED, message__in=messages
        )
        .order_by("at")
        .last()
    )
    if pasted is None or last is None:
        return None
    return (last.at - pasted.at).total_seconds() / len(messages)


def median_seconds_per_message() -> float | None:
    """문맥 테넌트의 다 끝난 묶음들의 건당 확인 시간 중앙값."""
    values = [v for p in Paste.objects.all() if (v := seconds_per_message(p)) is not None]
    return median(values) if values else None
