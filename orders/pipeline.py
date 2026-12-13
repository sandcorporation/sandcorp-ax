"""읽기 → 거래처 → 품목 → 대조를 한 묶음에 돌린다. 앱과 평가 명령이 같이 쓴다.

DB 는 단어지도를 찾을 때만 읽고, 초안은 저장하지 않는다. 지난 주문(`rows`)은 부르는 쪽이 준다.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

from sandcorp_kit.core.principal import Principal

from orders import reading
from orders.check import (
    Customer,
    Known,
    Product,
    Received,
    check,
    customer_of,
    lines_of,
    span_of,
)
from orders.context import (
    LedgerRow,
    customer_candidates,
    customer_words,
    find_customers,
    past_context,
    product_candidates,
    with_found,
)
from orders.draft import Draft


@dataclass(frozen=True)
class Sources:
    """거래처·품목 기준 자료와 지난 주문."""

    customers: tuple[Customer, ...]
    products: tuple[Product, ...]
    rows: Sequence[LedgerRow] = ()


@dataclass(frozen=True)
class Bundle:
    drafts: tuple[Draft, ...] = ()
    failures: tuple[str, ...] = ()  # 실패한 호출의 까닭(건 읽기가 실패하면 초안이 없다)

    @property
    def capped(self) -> bool:
        return reading.CAPPED in self.failures


def known_at_intake(
    text: str, customers: Sequence[Customer], sender_codes: Sequence[str] = ()
) -> str:
    """접수 때 하나로 정해지는 거래처(없으면 빈 글): 같은 보낸 사람의 확인한 건이 모두 한 곳이거나,
    글의 전화번호가 한 곳의 것. 둘이 어긋나면 정하지 않는다."""
    found: list[set[str]] = []
    history = set(sender_codes) & {c.code for c in customers}
    if len(history) == 1 and len(set(sender_codes)) == 1:
        found.append(history)
    numbers = ["".join(c for c in line if c.isdigit()) for line in lines_of(text)]
    phones = {
        c.code
        for c in customers
        if (phone := "".join(x for x in c.phone if x.isdigit()))
        and any(phone in n for n in numbers)
    }
    if len(phones) == 1:
        found.append(phones)
    codes: set[str] = set().union(*found)
    return codes.pop() if len(codes) == 1 else ""


def item_basis(text: str, code: str, sources: Sources) -> reading.ItemBasis:
    """그 거래처의 맥락과 `text` 에 대한 품목 후보."""
    context = past_context(code, sources.rows, words=customer_words(code))
    found = product_candidates(text, sources.products, context, code)
    return reading.ItemBasis(sources.products, found, context)


def read_bundle(
    principal: Principal,
    text: str,
    *,
    received: Received,
    sources: Sources,
    sender_codes: Sequence[str] = (),
    trail: Callable[[str], reading.Trail] = lambda call: reading.Trail(),
) -> Bundle:
    """한 묶음을 읽고 건마다 초안을 낸다. `trail` 은 호출 이름(`reading.CASE` 등)마다 남길 것."""
    once = known_at_intake(text, sources.customers, sender_codes)
    first = item_basis(text, once, sources) if once else None
    cases = reading.read_case(
        principal,
        text,
        received=received,
        customers=sources.customers,
        candidates=customer_candidates(text, sources.customers),
        items=first,
        trail=trail(reading.ONCE if first else reading.CASE),
    )
    if cases.answer is None:
        return Bundle(failures=(cases.failure,))
    drafts: list[Draft] = []
    failures: list[str] = []
    for case in cases.answer["cases"]:
        known = Known(
            sources.customers,
            sources.products,
            customer_words=find_customers(case),
            sender_codes=tuple(sender_codes),
        )
        code = customer_of(text, case, known, received)[0].code or ""
        basis, answer = None, None
        if first and code == once:
            basis, answer = first, case
        elif case.get("kind") != "other":
            start, end = span_of(case, lines_of(text))
            basis = item_basis("\n".join(lines_of(text)[start - 1 : end]), code, sources)
            items = reading.read_items(
                principal, text, first=start, last=end, basis=basis, trail=trail(reading.ITEMS)
            )
            answer = items.answer
            if answer is None:
                failures.append(items.failure)
        drafts.append(_draft(text, case, answer, _with_basis(known, basis), code, received))
    return Bundle(tuple(drafts), tuple(failures))


def _with_basis(known: Known, basis: reading.ItemBasis | None) -> Known:
    if basis is None:
        return known
    return replace(
        known,
        shown=basis.candidates.codes,
        cut=basis.candidates.cut,
        context=basis.context,
    )


def _draft(
    text: str,
    case: Mapping[str, Any],
    answer: Mapping[str, Any] | None,
    known: Known,
    code: str,
    received: Received,
) -> Draft:
    if answer is not None:
        known = with_found(known, answer, code)
    return check(text, case, answer, known, received)
