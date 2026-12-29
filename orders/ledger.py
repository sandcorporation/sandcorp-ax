"""장부 대조: 장부 줄, 이을 기존 주문, 지난 주문, 중복 판정. DB·AI·Django 를 모른다."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date

from intake.text import norm
from orders.catalog import Reference, md, short_customer_label
from orders.draft import (
    Draft,
    Line,
    Link,
    Number,
    PastOrder,
    as_float,
    tidy,
    unpicked_item,
)
from orders.units import same_unit

CANCELLED = "취소"
LINK_MANUAL = "장부에서 직접 고치세요"  # 이을 주문이 id 없는 줄일 때


@dataclass
class Row:
    """장부(주문운영 쪽 엑셀 + 아직 안 쓰인 확인 주문) 한 줄."""

    id: str
    received_at: str
    by: str = ""
    source: str = ""
    customer_name: str = ""
    customer_code: str | None = None
    customer_cands: list[str] = field(default_factory=list)
    item_raw: str = ""
    code: str | None = None
    qty: Number = 0
    unit: str = ""
    price: Number | None = None
    delivery_date: str = ""
    shipped: bool = False
    status: str = "정상"
    check: str = ""
    note: str = ""
    original: str = ""
    driver: str = ""
    seq: str = ""
    at: str = ""
    printed: bool = False
    alert: str = ""
    mismatch: bool = False  # 엑셀 사본에 같은 id 두 줄 — 그 id 로 쓰지 않는다
    unsynced: bool = False  # 앱에서 고쳤는데 아직 엑셀 사본에 없는 값
    anon: bool = False  # 파일 사본의 id 없는 줄 — 중복·지난 주문 판정에만 쓴다(`id` 는 임시)


def row_customer_name(ref: Reference, row: Row) -> str:
    """저장하는 글의 거래처 — 이름만.

    원장·넘길 일 까닭·단가 일감은 보관 기한 뒤에도 남는다(#304).
    """
    c = ref.customer(row.customer_code)
    if c:
        return c.name
    return f"{row.customer_name} (거래처 미확정)" if row.customer_cands else row.customer_name


def row_customer_label(ref: Reference, row: Row) -> str:
    """화면의 거래처 — 동명이면 구분 값까지. 저장하는 글에는 `row_customer_name`."""
    c = ref.customer(row.customer_code)
    return short_customer_label(ref, c) if c else row_customer_name(ref, row)


def row_item_label(ref: Reference, row: Row) -> str:
    p = ref.product(row.code)
    return f"{p.name} {p.spec}" if p else row.item_raw


def row_summary(ref: Reference, row: Row, *, with_time: bool = False, stored: bool = False) -> str:
    """장부 줄 한 줄. `stored` 는 저장하는 글(거래처는 이름만)."""
    qty = f"{tidy(row.qty)}{row.unit or ''}"
    st = " [취소]" if row.status == CANCELLED else " [출고]" if row.shipped else " [미출고]"
    who = (row_customer_name if stored else row_customer_label)(ref, row)
    what = row_item_label(ref, row)
    dup = " [엑셀에 겹친 줄]" if row.mismatch else ""
    when = md(row.received_at)
    if with_time and len(row.at) >= 16:
        when = f"{when} {row.at[11:16]}"
    return f"{when} {who} · {what} {qty}{st}{dup}"


def row_origin(row: Row) -> str:
    """장부 줄의 때 · 받은 길 · 넣은 사람 — 장부에 없는 칸은 빼고."""
    when = f"{md(row.at[:10])} {row.at[11:16]}".strip() if row.at else ""
    by = f"입력 {row.by}" if row.by else ""
    return " · ".join(x for x in (when or md(row.received_at), row.source, by) if x)


def _entered_by(rows: Sequence[Row]) -> str:
    names = "·".join(r.by for r in rows if r.by)
    return f"입력: {names}, " if names else ""


def _strip_honorific(s: str) -> str:
    return re.sub(r"(씨|님)$", "", s)


def customer_rows(draft: Draft, ledger: Sequence[Row]) -> list[Row]:
    code = draft.customer.code
    pool = [code] if code else draft.customer.candidates
    name_key = _strip_honorific(norm(draft.sender))

    def hit(r: Row) -> bool:
        if r.customer_code and r.customer_code in pool:
            return True
        if not r.customer_code and any(c in pool for c in r.customer_cands):
            return True
        return bool(
            not code
            and not pool
            and name_key
            and _strip_honorific(norm(r.customer_name)) == name_key
        )

    return [r for r in ledger if hit(r)]


def _newest_first(rows: Iterable[Row]) -> list[Row]:
    return sorted(rows, key=lambda r: r.received_at, reverse=True)


def refresh_links(ref: Reference, draft: Draft, ledger: Sequence[Row]) -> Draft:
    """변경·취소·확인 요청에 이을 기존 주문."""
    draft.links = []
    draft.link_note = ""
    if draft.kind not in ("change", "cancel", "inquiry"):
        draft.selected_links = []
        return draft
    rows = [r for r in customer_rows(draft, ledger) if r.status != CANCELLED]
    if draft.kind != "inquiry":
        rows = [r for r in rows if not r.shipped]
    manual = draft.kind != "inquiry" and any(r.anon for r in rows)
    rows = [r for r in rows if not r.anon]
    picked = rows
    if draft.mentioned_codes:
        mentioned = [r for r in rows if r.code in draft.mentioned_codes]
        if mentioned:
            picked = mentioned
        elif rows:
            draft.link_note = "말한 품목과 맞는 주문이 없어 이 거래처 주문을 모두 보임"
    picked = _newest_first(picked)
    draft.links = [Link(r.id, row_summary(ref, r, with_time=True), r.code, r.by) for r in picked]
    if not draft.links:
        draft.link_note = (
            "이 거래처의 장부 주문이 없음"
            if draft.kind == "inquiry"
            else "연결할 미출고 주문이 없음"
        )
    if manual:
        draft.link_note = LINK_MANUAL
    groups: dict[str, list[Row]] = {}
    for r in picked:
        if r.code:
            groups.setdefault(r.code, []).append(r)
    draft.dup_warn = [
        f"{row_item_label(ref, g[0])} 장부에 {len(g)}줄({_entered_by(g)}"
        f"합계 {tidy(sum(as_float(r.qty) for r in g))}) — 같은 주문이 두 번 들어갔는지 확인"
        for g in groups.values()
        if len(g) > 1
    ]
    keep = [i for i in draft.selected_links if any(link.id == i for link in draft.links)]
    if keep:
        draft.selected_links = keep
    else:
        draft.selected_links = _preselect(draft, picked)
    return draft


def _preselect(draft: Draft, picked: Sequence[Row]) -> list[str]:
    """이을 주문을 미리 고른다 — 하나뿐이거나, 「A에서 B로」의 A 수량과 맞는 줄이 하나뿐일 때.

    변경·취소에서 품목을 못 정한 줄이 있거나 말한 품목의 주문이 없으면 고르지 않는다. 남은
    주문이 그 품목이 아닐 수 있다."""
    if draft.kind != "inquiry":
        if any(unpicked_item(x) for x in draft.lines):
            return []
        if draft.mentioned_codes and not any(r.code in draft.mentioned_codes for r in picked):
            return []
    if len(picked) == 1:
        return [picked[0].id]
    from_raw = draft.lines[0].from_qty if draft.kind == "change" and draft.lines else ""
    if not from_raw:
        return []
    wanted = as_float(from_raw)  # 새 초안의 「A에서」는 수다. 수가 아니면 고르지 않는다
    same = [r.id for r in picked if as_float(r.qty) == wanted]
    return same if len(same) == 1 else []


def past_orders(ref: Reference, draft: Draft, ledger: Sequence[Row]) -> list[PastOrder]:
    seen: set[str] = set()
    out = []
    for r in _newest_first(
        x for x in customer_rows(draft, ledger) if x.status != CANCELLED and x.code
    ):
        if r.code is None or r.code in seen:
            continue
        seen.add(r.code)
        out.append(PastOrder(r.id, r.code, r.qty, r.unit, r.received_at, row_summary(ref, r)))
        if len(out) == 3:
            break
    return out


def _day_diff(a: str, b: str) -> int:
    return abs((date.fromisoformat(a) - date.fromisoformat(b)).days)


def qty_keys(ref: Reference, qty: object, unit: str | None, code: str | None) -> list[str]:
    """비교용 수량 열쇠: 단가표 단위 수량은 숫자만, 묶음 품목은 낱개로 적힌 것도 묶음으로."""
    p, pk, n = ref.product(code), ref.pack(code), as_float(qty)
    if not p or not n > 0:
        return []
    out = []
    if not unit or same_unit(unit, p.unit):
        out.append(str(tidy(n)))
    if pk and (not unit or same_unit(unit, pk.piece)) and n % pk.per == 0:
        out.append(str(tidy(n / pk.per)))
    if unit and not same_unit(unit, p.unit) and not (pk and same_unit(unit, pk.piece)):
        out.append(f"{tidy(n)}{unit}")
    return out


@dataclass(frozen=True)
class DupRow:
    id: str
    summary: str
    origin: str


@dataclass(frozen=True)
class Duplicate:
    line: int
    rows: list[DupRow]


def find_duplicates(ref: Reference, draft: Draft, ledger: Sequence[Row] | None) -> list[Duplicate]:
    """확인을 막는 중복 — 정해진 품목의 줄만 본다."""
    codes = [[line.code] if line.code else [] for line in draft.lines]
    return _duplicates(ref, draft, ledger, codes)


def suspect_duplicates(
    ref: Reference, draft: Draft, ledger: Sequence[Row], hints: Mapping[int, Sequence[str]]
) -> list[Duplicate]:
    """미리 알리기 — 품목이 안 정해진 줄은 후보(해석 후보와 `hints` 의 줄별 AI 후보)로도 비교한다.
    확인은 막지 않는다."""
    codes = [
        [line.code] if line.code else [*line.item_cands, *hints.get(i, ())]
        for i, line in enumerate(draft.lines)
    ]
    return _duplicates(ref, draft, ledger, codes)


def _duplicates(
    ref: Reference, draft: Draft, ledger: Sequence[Row] | None, codes: Sequence[Sequence[str]]
) -> list[Duplicate]:
    """줄마다 `codes` 의 품목으로, 같은 거래처의 하루 안팎 같은 수량 장부 줄."""
    code = draft.customer.code
    if draft.kind != "order" or not code or not ledger or draft.more:
        return []
    out = []
    for i, (line, wanted) in enumerate(zip(draft.lines, codes, strict=True)):
        qty = ordered_qty(draft, line)
        keys = {c: found for c in wanted if (found := qty_keys(ref, qty, line.unit, c))}
        if not keys:
            continue
        rows = [
            r
            for r in ledger
            if r.status != CANCELLED
            and r.code in keys
            and (r.customer_code == code or (not r.customer_code and code in r.customer_cands))
            and r.received_at
            and _day_diff(r.received_at, draft.date) <= 1
            and any(k in keys[r.code] for k in qty_keys(ref, r.qty, r.unit, r.code))
        ]
        if rows:
            out.append(
                Duplicate(i, [DupRow(r.id, row_summary(ref, r), row_origin(r)) for r in rows])
            )
    return out


def ordered_qty(draft: Draft, line: Line) -> Number:
    """장부에 넣고 장부와 견주는 수량. 「곳마다」의 곱하기는 여기 한 곳뿐이다."""
    return tidy(round(as_float(line.qty) * draft.times(line), 3))


def needs_price(row: Row) -> bool:
    """단가 미확인: 취소 안 된 줄 중 단가가 비었음. 거래처를 기다리는 줄은 거래처부터 정한다."""
    return row.status != CANCELLED and row.price is None and bool(row.customer_code)
