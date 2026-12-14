"""확인 검사와 확인: 빈 칸을 막고 장부 줄·넘길 일·정한 환산을 만든다. DB·AI·Django 를 모른다."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from typing import TypedDict

from orders.catalog import Reference, customer_label, md
from orders.draft import (
    Ask,
    CustomerPick,
    Draft,
    Kind,
    Line,
    as_float,
    tidy,
    unpicked_item,
)
from orders.ledger import (
    CANCELLED,
    Row,
    find_duplicates,
    ordered_qty,
    past_orders,
    refresh_links,
    row_summary,
)
from orders.units import Recall, adds_half, apply_memory, same_unit, unit_issue


class Missing(TypedDict):
    field: str
    msg: str


class MissingFields(ValueError):
    def __init__(self, missing: Sequence[Missing]) -> None:
        self.missing = list(missing)
        blank = [m["msg"] for m in missing if not m["field"].endswith(".dup")]
        dups = [m["msg"] for m in missing if m["field"].endswith(".dup")]
        parts = ([f"빈 칸: {', '.join(blank)}"] if blank else []) + (
            [f"장부에 같은 주문: {', '.join(dups)}"] if dups else []
        )
        super().__init__(" · ".join(parts))


@dataclass
class HandoffRecord:
    at: str
    to: str
    customer: str
    text: str
    reason: str


@dataclass
class State:
    ledger: list[Row] = field(default_factory=list)
    handoffs: list[HandoffRecord] = field(default_factory=list)
    seq: int = 0


def set_customer(
    ref: Reference,
    draft: Draft,
    code: str | None,
    ledger: Sequence[Row],
    recall: Recall | None = None,
) -> Draft:
    """거래처를 고른 뒤 다시 계산."""
    draft.customer = CustomerPick(
        code or None,
        [] if code else draft.customer.candidates,
        "" if code else draft.customer.reason,
        draft.customer.warn,
    )
    apply_memory(ref, draft, recall)
    if draft.ref_past:
        draft.past_orders = past_orders(ref, draft, ledger)
    return refresh_links(ref, draft, ledger)


def set_kind(ref: Reference, draft: Draft, kind: Kind, ledger: Sequence[Row]) -> Draft:
    """종류를 바꾼다. 글은 다시 읽지 않는다."""
    draft.kind = kind
    if kind in ("order", "change") and not draft.lines:
        draft.lines = [Line()]
    return refresh_links(ref, draft, ledger)


def dropped_part(kept: Sequence[Line], line: Line) -> str:
    """뺀 줄 하나가 비고에 싣는 말. 원문이 없으면 빈 글."""
    shared = line.line_text in {x.line_text for x in kept}
    text = line.raw if shared else line.line_text or line.raw
    return f"뺀 줄: {text}" if text else ""


def keep_dropped(draft: Draft, dropped: Sequence[Line]) -> None:
    """사람이 뺀 줄의 원문은 「뺀 줄: …」로 비고 끝에 싣는다 — 어떤 꼴이든 잃지 않는다(#374).

    글 줄의 다른 품목이 남으면 뺀 조각만 적는다(줄 전체는 남는 줄의 「받은 품목 글」에 있다).
    """
    for part in dict.fromkeys(dropped_part(draft.lines, line) for line in dropped):
        if part and f" / {part} / " not in f" / {draft.note} / ":
            draft.note = " / ".join(filter(None, [draft.note, part]))


QTY_LIMIT = 999_999_999  # `OrderLine.qty`(12,3)에 담기는 크기


_ASK_MSG = {
    "date": "배송일({})",
    "places": "수량({} 곳마다인지)",
    "split": "손님마다 빈 줄로 띄우세요",
}


def validate(ref: Reference, draft: Draft, ledger: Sequence[Row] | None = None) -> list[Missing]:
    """빈 칸. `ledger` 를 주면 장부 중복까지 본다(화면·확인은 늘 준다)."""
    miss: list[Missing] = []
    if draft.kind != "other" and not draft.customer.code:
        miss.append({"field": "customer", "msg": "거래처"})
    if draft.kind == "order":
        if not draft.lines:
            miss.append({"field": "lines", "msg": "품목 줄"})
        for i, line in enumerate(draft.lines):
            if not line.code:
                miss.append({"field": f"line{i}.code", "msg": f"{i + 1}줄 품목"})
            if not 0 < ordered_qty(draft, line) < QTY_LIMIT:
                miss.append({"field": f"line{i}.qty", "msg": f"{i + 1}줄 수량"})
            if not line.unit:
                miss.append({"field": f"line{i}.unit", "msg": f"{i + 1}줄 단위"})
            elif issue := unit_issue(ref, line, line.code):
                miss.append({"field": f"line{i}.unit", "msg": f"{i + 1}줄 단위({issue})"})
        asked_date = any(a.kind == "date" for a in draft.asks or ())
        if not draft.delivery_date and not asked_date:
            miss.append({"field": "deliveryDate", "msg": "배송일"})
        miss += _unanswered(draft, draft.asks or ())
        if ledger is not None:
            for dup in find_duplicates(ref, draft, ledger):
                ok = draft.lines[dup.line].dup_ok
                if any(r.id not in ok for r in dup.rows):
                    miss.append(
                        {
                            "field": f"line{dup.line}.dup",
                            "msg": f"{dup.line + 1}줄",
                        }
                    )
    if draft.kind == "cancel" and not draft.selected_links:
        miss.append({"field": "links", "msg": "취소할 기존 주문"})
    if draft.kind == "change":
        if len(draft.selected_links) != 1:
            miss.append({"field": "links", "msg": "바꿀 기존 주문 1건"})
        if len(draft.lines) > 1:  # 첫 줄만 반영하므로 나머지를 말없이 버리지 않는다
            miss.append({"field": "lines", "msg": "바꿀 품목은 1줄"})
        first = draft.lines[0] if draft.lines else None
        if first is None or not 0 < ordered_qty(draft, first) < QTY_LIMIT:
            miss.append({"field": "line0.qty", "msg": "바꿀 수량"})
        # 새 주문으로 읽은 건을 변경으로 바꿔도 곳 물음은 남는다
        miss += _unanswered(draft, [a for a in (draft.places_ask, draft.date_ask) if a])
        if not draft.delivery_date and any(q.name == "delivery" for q in draft.questions):
            miss.append({"field": "deliveryDate", "msg": "배송일"})
        if first and unpicked_item(first):  # 못 정한 품목의 수량을 다른 품목 주문에 쓰지 않는다
            miss.append({"field": "line0.code", "msg": "바꿀 품목"})
        link = next(
            (x for x in draft.links if draft.selected_links and x.id == draft.selected_links[0]),
            None,
        )
        code = (first.code if first else None) or (link.code if link else None)
        if first and (issue := unit_issue(ref, first, code)):
            miss.append({"field": "line0.unit", "msg": f"바꿀 단위({issue})"})
    return miss


def _unanswered(draft: Draft, asks: Sequence[Ask]) -> list[Missing]:
    return [
        {"field": f"ask.{a.kind}", "msg": _ASK_MSG[a.kind].format("·".join(a.words))}
        for a in asks
        if not (a.answer or (a.kind == "date" and draft.delivery_date))
    ]


@dataclass(frozen=True)
class Confirmed:
    state: State
    done: list[str]
    added: list[Row]
    changed: list[Row]
    # 사람이 정한 환산: (거래처, 품목, 말 단위) → (단위, 배수)
    units: dict[tuple[str, str, str], tuple[str, float]] = field(default_factory=dict)


def confirm(ref: Reference, draft: Draft, state: State, *, by: str = "한") -> Confirmed:
    miss = validate(ref, draft, state.ledger)
    if miss:
        raise MissingFields(miss)
    ledger = [replace(r) for r in state.ledger]
    handoffs = list(state.handoffs)
    units: dict[tuple[str, str, str], tuple[str, float]] = {}
    seq = state.seq
    today = draft.date
    cust = ref.customer(draft.customer.code)
    who = customer_label(ref, cust) if cust else draft.sender
    done: list[str] = []
    added: list[Row] = []
    changed: list[Row] = []
    source = draft.source or "카톡"
    stamp = f"{md(today)} {source}"

    def add_note(row: Row, s: str) -> None:
        row.note = f"{row.note} / {s}" if row.note else s

    def after_print(row: Row, what: str) -> None:
        """인쇄한 배차표에 있던 주문을 바꾸면 눈에 띄게 + 배차에 넘김."""
        if not row.printed:
            return
        row.alert = f"인쇄 후 {what}({stamp})"
        handoffs.append(
            HandoffRecord(draft.at, "배차", who, draft.text, f"{row.alert}: {said(row)}")
        )
        done.append(f"넘김: 배차 — {row.alert}")

    def remember(line: Line, code: str | None) -> None:
        """말 단위가 단가표와 달랐던 줄: 사람이 정한 단위·배수."""
        p = ref.product(code)
        if not p or not cust or not line.unit_raw or same_unit(line.unit_raw, p.unit):
            return
        if p.pack and same_unit(line.unit_raw, p.pack.piece):
            return
        if adds_half(line.unit_raw):
            return
        if not as_float(line.qty_raw) > 0 or line.unit != p.unit:
            return
        ratio = tidy(as_float(line.qty) / as_float(line.qty_raw))
        units[cust.code, p.code, line.unit_raw] = (p.unit, float(ratio))

    def find(row_id: str) -> Row:
        return next(r for r in ledger if r.id == row_id)

    def said(row: Row) -> str:
        """원장 `done`·넘길 일 까닭에 남는 글."""
        return row_summary(ref, row, stored=True)

    if draft.kind == "order":
        assert cust is not None
        for line in draft.lines:
            seq += 1
            remember(line, line.code)
            row = Row(
                id=f"K{seq}",
                received_at=today,
                at=draft.at or "",
                by=by,
                source=source,
                customer_name=cust.name,
                customer_code=cust.code,
                item_raw=line.line_text or line.raw,
                code=line.code,
                qty=ordered_qty(draft, line),
                unit=line.unit or "",
                price=None if line.price is None else tidy(line.price),
                delivery_date=draft.delivery_date,
                note=draft.note,
                original=draft.text,
            )
            ledger.append(row)
            added.append(row)
            done.append(f"장부 추가: {said(row)}")
    elif draft.kind == "cancel":
        for row_id in draft.selected_links:
            row = find(row_id)
            row.status = CANCELLED
            add_note(row, f"취소({stamp})")
            changed.append(row)
            done.append(f"취소: {said(row)} — 새 줄 없음")
            after_print(row, "취소")
    elif draft.kind == "change":
        row = find(draft.selected_links[0])
        line = draft.lines[0]
        before = f"{tidy(row.qty)}{row.unit or ''}"
        remember(line, line.code or row.code)
        row.qty = ordered_qty(draft, line)
        if line.unit:
            row.unit = line.unit
        if line.code:
            row.code = line.code
        # 비고 칸 값(#368). 이미 적힌 말이면 되풀이하지 않는다
        if draft.note and f" / {draft.note} / " not in f" / {row.note} / ":
            add_note(row, draft.note)
        what = f"{before} → {row.qty}{row.unit or ''}"
        if draft.delivery_date and draft.delivery_date != row.delivery_date:
            what += f", 배송 {md(row.delivery_date) or '미정'} → {md(draft.delivery_date)}"
            row.delivery_date = draft.delivery_date
        add_note(row, f"변경({stamp}): {what}")
        changed.append(row)
        done.append(f"변경: {said(row)} — 새 줄 없음")
        after_print(row, f"변경 {what}")
    elif draft.kind == "inquiry":
        msg = f"거래처 확인 요청({stamp}): {draft.text.replace(chr(10), ' ')}"
        for row_id in draft.selected_links:
            row = find(row_id)
            row.check = f"{row.check} / {msg}" if row.check else msg
            changed.append(row)
            done.append(f"확인 요청 표시: {said(row)}")
        reason = " / ".join(draft.dup_warn) or "기존 주문 확인 요청"
        handoffs.append(HandoffRecord(draft.at, "접수 확인", who, draft.text, reason))
        if not draft.selected_links:
            done.append("넘길 일에 확인 요청 추가 (연결한 주문 없음)")
    for h in draft.handoffs:
        handoffs.append(HandoffRecord(draft.at, h.to, who, draft.text, h.reason))
        done.append(f"넘김: {h.to}")
    if draft.kind == "other" and not draft.handoffs:
        handoffs.append(HandoffRecord(draft.at, "접수 확인", who, draft.text, "주문 아님"))
        done.append("넘길 일에 추가")
    return Confirmed(State(ledger, handoffs, seq), done, added, changed, units)
