"""읽기와 대조의 근거 자료를 모은다: 기준 자료, 지난 주문 맥락, 후보, 단어지도에서 찾은 것.

`past_context`·`candidates` 는 받은 값만 보고, 나머지는 문맥 테넌트의 DB 를 읽는다.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any, Protocol

from orders import wordmap
from orders.check import (
    Bought,
    Context,
    Customer,
    Known,
    PastLine,
    PastOrder,
    Product,
    SaidWord,
)
from orders.draft import Number, key_of
from orders.models import Customer as CustomerRow
from orders.models import Product as ProductRow
from orders.models import Word

CUSTOMER_LIMIT = 20
PRODUCT_LIMIT = 60
RECENT_ORDERS = 5
CANCELLED = "취소"


class LedgerRow(Protocol):
    """지난 주문을 모을 때 보는 장부 줄의 칸."""

    id: str
    received_at: str
    at: str
    customer_name: str
    customer_code: str | None
    code: str | None
    qty: Number
    unit: str
    status: str


def master() -> tuple[tuple[Customer, ...], tuple[Product, ...]]:
    """지금의 기준 자료."""
    customers = tuple(
        Customer(c.code, c.name, c.contact, c.phone) for c in CustomerRow.objects.all()
    )
    products = tuple(
        Product(p.code, p.name, p.spec, p.unit, p.price, p.pack_per, p.pack_piece)
        for p in ProductRow.objects.all()
    )
    return customers, products


def customer_words(code: str) -> tuple[SaidWord, ...]:
    """그 거래처가 쓰는 말."""
    found = Word.objects.filter(kind=Word.Kind.ITEM, customer=code, deleted=False).order_by("id")
    return tuple(SaidWord(w.pk, w.word, w.code) for w in found) if code else ()


def past_context(
    code: str, rows: Iterable[LedgerRow], *, name: str = "", words: tuple[SaidWord, ...] = ()
) -> Context:
    """그 거래처의 맥락. 「취소」 줄은 뺀다.

    `name` 은 거래처 코드가 비어 있는 장부 줄을 이름으로 이을 때 쓴다 — 같은 이름의 거래처가
    또 있으면 비워서 넘긴다.
    """
    if not code:
        return Context()
    mine = sorted(
        (
            r
            for r in rows
            if r.status != CANCELLED
            and r.code
            and (
                r.customer_code == code
                or (name and not r.customer_code and r.customer_name == name)
            )
        ),
        key=lambda r: (r.received_at, r.at),
        reverse=True,
    )
    by_code: dict[str, list[LedgerRow]] = {}
    orders: dict[tuple[str, str], list[LedgerRow]] = {}
    for r in mine:
        by_code.setdefault(str(r.code), []).append(r)
        orders.setdefault((r.received_at, r.at), []).append(r)
    return Context(
        bought=tuple(_bought(item, found) for item, found in by_code.items()),
        recent=tuple(
            PastOrder(
                received,
                tuple(PastLine(r.id, str(r.code), r.qty or None, r.unit) for r in lines),
            )
            for (received, _), lines in list(orders.items())[:RECENT_ORDERS]
        ),
        words=words,
    )


def _bought(code: str, found: Sequence[LedgerRow]) -> Bought:
    """`found` 는 최근 것부터. 흔한 수량은 가장 잦은 것, 같으면 최근 것."""
    amounts = [(r.qty, r.unit) for r in found if r.qty]
    qty, unit = max(amounts, key=amounts.count) if amounts else (None, found[0].unit)
    return Bought(code, len(found), found[0].received_at[:10], qty, unit, found[0].id)


# ── 후보 ─────────────────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Candidates:
    codes: tuple[str, ...]
    total: int  # 기준 자료의 전체 개수

    @property
    def cut(self) -> bool:
        return len(self.codes) < self.total


def _pairs(text: str) -> set[str]:
    """글자 두 개씩. 띄어쓰기는 접는다."""
    letters = "".join(c for c in text.casefold() if c.isalpha())
    return {letters[i : i + 2] for i in range(len(letters) - 1)} | set(letters)


def candidates(
    text: str, names: Mapping[str, str], *, keep: Collection[str] = (), limit: int = PRODUCT_LIMIT
) -> Candidates:
    """AI 에 보일 코드. `keep`(산 것·단어지도에 맞은 것)은 수와 상관없이 모두, 나머지는 글자가
    많이 겹치는 차례로 `limit` 까지. `names` 는 코드 → 맞춰 볼 글."""
    seen = _pairs(text)
    chosen = [c for c in dict.fromkeys(keep) if c in names]
    rest = sorted(
        (c for c in names if c not in chosen),
        key=lambda c: (-len(seen & _pairs(names[c])), c),
    )
    chosen += rest[: max(0, limit - len(chosen))]
    return Candidates(tuple(chosen), len(names))


def product_candidates(
    text: str, products: Sequence[Product], context: Context, customer: str = ""
) -> Candidates:
    """건의 글에 대한 품목 후보. 산 품목과, 글에 든 단어지도 말의 품목은 모두 넣는다."""
    flat = key_of(text)
    said = [
        w.code
        for w in Word.objects.filter(
            kind=Word.Kind.ITEM, customer__in={"", customer}, deleted=False
        ).order_by("id")
        if w.key in flat
    ]
    names = {p.code: f"{p.name} {p.spec}" for p in products}
    return candidates(text, names, keep=[*(b.code for b in context.bought), *said])


def customer_candidates(text: str, customers: Sequence[Customer]) -> Candidates:
    names = {c.code: f"{c.name} {c.contact}" for c in customers}
    flat = key_of(text)
    said = [
        w.code
        for w in Word.objects.filter(kind=Word.Kind.CUSTOMER, deleted=False).order_by("id")
        if w.key in flat
    ]
    named = [c.code for c in customers if key_of(c.name) in flat]
    return candidates(text, names, keep=[*named, *said], limit=CUSTOMER_LIMIT)


# ── 대조 앞에서 찾아 둘 것 ────────────────────────────────────────────────────────────────


def customer_nicknames() -> tuple[tuple[str, str], ...]:
    """거래처를 부르는 말 모두 — (key_of 한 말, 거래처 코드). 건에 거래처가 둘인지 볼 때 쓴다."""
    rows = Word.objects.filter(kind=Word.Kind.CUSTOMER, deleted=False)
    return tuple(rows.values_list("key", "code"))


def find_customers(case: Mapping[str, Any]) -> dict[str, wordmap.Found]:
    """건 답의 거래처 말·주문처 이름·보낸 사람 → 단어지도의 거래처."""
    party = case.get("party") or {}
    said = (case.get("customer"), party.get("name"), case.get("sender"))
    words = [str(x.get("quote") or "") for x in said if isinstance(x, Mapping)]
    return {key_of(w): wordmap.find(w, kind=Word.Kind.CUSTOMER) for w in words if key_of(w)}


def with_found(known: Known, items: Mapping[str, Any], customer: str) -> Known:
    """품목 답의 말·단위를 단어지도에서 찾아 근거 자료에 싣는다."""
    words: dict[str, wordmap.Found] = {}
    units: dict[tuple[str, str], wordmap.Found] = {}
    for row in items.get("lines") or []:
        said = str((row.get("said") or {}).get("quote") or "")
        if not key_of(said):
            continue
        found = words.setdefault(key_of(said), wordmap.find(said, customer))
        unit = str((row.get("unit") or {}).get("value") or "")
        if not key_of(unit):
            continue
        codes = [row.get("code"), *(row.get("matches") or [])]
        codes += [h.code for h in (*found.own, *found.common)]
        codes += [p.code for p in known.products if key_of(p.name) == key_of(said)]
        for code in {c for c in codes if c}:
            units[key_of(unit), code] = wordmap.find(unit, customer, kind=Word.Kind.UNIT, item=code)
    return replace(known, words=words, unit_words=units)
