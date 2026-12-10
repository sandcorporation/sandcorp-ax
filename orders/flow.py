"""주문 접수 흐름: 확인함 틀(`intake`)에 꽂는 자리.

초안 칸(거래처·품목·수량·배송일), 파서, 후보(거래처·품목·「저번 거」·중복·단가), 변경·취소,
배송 문의 답, 엑셀 주문장부 쓰기 칸과 원래 줄(id) 찾기, 배차(출력)를 맡는다.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from decimal import Decimal
from typing import Any

from django.contrib.auth.base_user import AbstractBaseUser
from django.http import QueryDict

from intake import flows
from intake.models import Message
from orders import ai, dispatch, parser, reference, services
from orders.models import OrderLine


@dataclass(frozen=True)
class Answer:
    """배송 문의에 답할 정보(읽기 전용): 주문, 배송일, 회차."""

    order: str
    delivery: str
    round: str


def _number(raw: str) -> parser.Number | None:
    try:
        return parser.number(raw) if raw.strip() else None
    except ValueError:
        return None


MAX_LINES = 20


def edits(post: QueryDict) -> services.Edits:
    """확인함에서 사람이 고른·고친 값. 「이 줄 빼기」를 고른 줄은 뺀다."""
    kind = post.get("kind", "other")
    count = min(int(post.get("lines", "0") or 0), MAX_LINES)
    return services.Edits(
        kind=kind if kind in parser.KIND_LABEL else "other",  # type: ignore[arg-type]
        customer=post.get("customer") or None,
        lines=[
            services.LineEdit(
                code=post.get(f"code-{i}") or None,
                qty=_number(str(post.get(f"qty-{i}", ""))),
                unit=str(post.get(f"unit-{i}", "")).strip() or None,
                at=i,
            )
            for i in range(count)
            if not post.get(f"drop-{i}")
        ],
        delivery_date=str(post.get("delivery_date", "")),
        note=str(post.get("note", "")).strip(),
        selected_links=post.getlist("link"),
        dup_ok={i: post.getlist(f"dup-{i}") for i in range(count)},
        lines_posted=count > 0,
    )


def _md(ymd: str) -> str:
    return parser.md(ymd) if ymd else "—"


def cells(line: OrderLine) -> dict[str, Any]:
    """엑셀 주문장부 한 줄의 칸들(서버 칸 이름 → 값). 도우미 설정이 칸 이름을 열에 잇는다."""
    qty = line.qty.normalize() if isinstance(line.qty, Decimal) else line.qty
    return {
        "id": line.ref,
        "received_at": line.received_on.isoformat(),
        "at": line.at,
        "source": line.source,
        "by": line.by,
        "customer_code": line.customer_code,
        "customer_name": line.customer_name,
        "item_raw": line.item_raw,
        "code": line.code,
        "qty": str(qty),
        "unit": line.unit,
        "price": line.price,
        "delivery_date": line.delivery_on.isoformat() if line.delivery_on else "",
        "status": line.status,
        "check": line.asked,
        "note": line.note,
    }


LINK_KINDS = ("change", "cancel", "inquiry")


@dataclass(frozen=True)
class LinkPicker:
    """「기존 주문」 고르기 칸. 처리를 바꾸는 즉시 보이도록 다른 처리의 초안에도 후보를 둔다."""

    shown: bool
    links: list[parser.Link]
    selected: list[str]
    note: str


def _link_picker(ref: parser.Reference, draft: parser.Draft, rows: list[parser.Row]) -> LinkPicker:
    if draft.kind in LINK_KINDS:
        return LinkPicker(True, draft.links, draft.selected_links, draft.link_note)
    probe = parser.refresh_links(ref, replace(draft, kind="change", selected_links=[]), rows)
    return LinkPicker(False, probe.links, [], probe.link_note)


class OrderFlow(flows.Flow):
    key = "orders"
    label = "주문 접수"
    kinds = parser.KIND_LABEL
    fields = (
        flows.Field("customer", "거래처"),
        flows.Field("item", "품목"),
        flows.Field("qty", "수량"),
    )
    card_template = "orders/_card.html"
    card_actions_template = "orders/_card_actions.html"
    tabs = (
        flows.Tab("orders:prices", "단가 확인", "prices"),
        flows.Tab("orders:dispatch", "배차", "dispatch"),
    )
    sheets = {"customers": "거래처", "products": "품목", services.SHEET: "주문장부"}  # noqa: RUF012
    write_sheet = services.SHEET

    def drafts(self, text: str, today: str) -> list[tuple[str, dict[str, Any]]]:
        return [(d.original, parser.draft_to_dict(d)) for d in services.parse(text, today)]

    def page_context(self) -> dict[str, Any]:
        return {"ref": reference.current()}

    def cards(self, messages: Sequence[Message], failed: flows.Card | None) -> list[flows.Card]:
        ref, rows = reference.current(), services.ledger_rows()
        by_id = {r.id: r for r in rows}
        picks = dispatch.picks()
        out: list[flows.Card] = []
        for message in messages:
            if failed and failed.message.pk == message.pk:
                card = failed
            else:
                card = flows.Card(message, services.current_draft(message))
            draft: parser.Draft = card.draft
            card.extra["picker"] = _link_picker(ref, draft, rows)
            card.extra["duplicates"] = {
                d.line: d.rows for d in parser.find_duplicates(ref, draft, rows)
            }
            if draft.kind == "inquiry":
                card.extra["answers"] = [
                    Answer(
                        link.summary,
                        _md(by_id[link.id].delivery_date),
                        dispatch.round_of(by_id[link.id], picks) or "—",
                    )
                    for link in draft.links
                    if link.id in by_id
                ]
            out.append(card)
        return out

    def failed_card(self, message: Message, post: QueryDict, error: flows.Missing) -> flows.Card:
        draft = services.apply_edits(services.current_draft(message), edits(post))
        return flows.Card(
            message,
            draft,
            errors=[m["msg"] for m in error.missing],
            missing={m["field"] for m in error.missing},
        )

    def confirm(self, message: Message, post: QueryDict, by: AbstractBaseUser) -> flows.Confirmed:
        try:
            return services.confirm(message, edits(post), by)
        except parser.MissingFields as e:
            raise flows.Missing([{"field": m["field"], "msg": m["msg"]} for m in e.missing]) from e

    def summary(self, message: Message) -> str:
        """「보낸 사람 · 본문」 — 원문의 날짜 줄·[이름] [시각] 머리는 뺀다."""
        draft = message.draft or {}
        body = str(draft.get("text") or "").replace("\n", " ") or message.text
        sender = str(draft.get("sender") or "")
        return f"{sender} · {body}" if sender else body

    def rework(self, message: Message, post: QueryDict, action: str) -> bool:
        """「줄 더하기」: 지금 고친 값(뺀 줄 포함)을 남기고 빈 줄 하나를 더한다."""
        if action != "add_line":
            return False
        change = edits(post)
        draft = services.apply_edits(services.current_draft(message), change)
        if len(draft.lines) < MAX_LINES:
            draft.lines.append(parser.Line())
        hints = message.ai.get("lines") if isinstance(message.ai, dict) else None
        if isinstance(hints, list) and change.lines_posted:  # AI 후보도 남은 줄을 따라간다
            message.ai["lines"] = [hints[e.at] if e.at < len(hints) else {} for e in change.lines]
        message.draft = parser.draft_to_dict(draft)
        message.save(update_fields=["draft", "ai"])
        return True

    def write_rows(self, ids: Sequence[str]) -> list[dict[str, Any]]:
        lines = OrderLine.objects.filter(ref__in=list(ids)).order_by("ref")
        return [{"id": x.ref, "cells": cells(x)} for x in lines]

    def on_snapshot(self, sheet: str, rows: list[dict[str, Any]]) -> None:
        if sheet in ("customers", "products"):
            reference.replace_part(sheet, rows)

    def ai_ask(self, message: Message, skip: Iterable[str]) -> flows.AiAsk | None:
        return ai.ask(parser.draft_from_dict(message.draft), skip)

    def ai_found(self, ask: flows.AiAsk, answer: object) -> dict[str, Any]:
        return ai.candidates(reference.current(), ask.wanted, answer)
