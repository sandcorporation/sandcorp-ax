"""읽기 → 거래처 → 품목 → 대조. 앱의 읽기 일감(`orders.intake_read`)과 평가 명령이 같이 쓴다.

DB 는 단어지도를 찾을 때만 읽고, 초안은 저장하지 않는다. 지난 주문(`rows`)은 부르는 쪽이 준다.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

from sandcorp_kit.core.principal import Principal

from orders import reading
from orders.check import (
    MANY_SPEAKERS,
    Customer,
    Known,
    Product,
    Received,
    check,
    customer_of,
    lines_of,
    named_stores,
    span_of,
)
from orders.context import (
    LedgerRow,
    customer_candidates,
    customer_nicknames,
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
    # 아래 둘은 평가 출력용이다 — 고객 글과 AI 답이 들어 있으니 로그·DB 에 남기지 않는다.
    details: tuple[str, ...] = ()  # `failures` 와 짝: 걸린 검사·자리·그 부분의 답
    answers: tuple[tuple[Mapping[str, Any], Mapping[str, Any] | None], ...] = ()  # 초안과 짝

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


def read_first(
    principal: Principal,
    text: str,
    *,
    received: Received,
    sources: Sources,
    once: str,
    trail: reading.Trail,
) -> tuple[reading.Reading, reading.ItemBasis | None]:
    """건 읽기. `once`(접수 때 정해진 거래처)가 있으면 그 맥락을 붙여 한 번에 읽는다."""
    first = item_basis(text, once, sources) if once else None
    answer = reading.read_case(
        principal,
        text,
        received=received,
        customers=sources.customers,
        candidates=customer_candidates(text, sources.customers),
        items=first,
        trail=trail,
    )
    return answer, first


def known_for(
    case: Mapping[str, Any],
    sources: Sources,
    sender_codes: Sequence[str] = (),
    skip: frozenset[str] = frozenset(),
) -> Known:
    return Known(
        sources.customers,
        sources.products,
        customer_words=find_customers(case),
        nicknames=customer_nicknames(),
        sender_codes=tuple(sender_codes),
        skip=skip,
    )


def code_of(text: str, case: Mapping[str, Any], known: Known, received: Received) -> str:
    """품목을 읽을 때 맥락을 보일 거래처. 정하지 못하면 빈 글."""
    pick = customer_of(text, case, known, received)[0]
    if pick.code or pick.reason != MANY_SPEAKERS or "customer" in known.skip:
        return pick.code or ""
    # 사람이 여럿이어도 글에 밝혀진 거래처가 하나면 그 맥락으로 읽는다 — 거래처는 대조가 정한다
    found = named_stores(text, case, known)
    return found.pop() if len(found) == 1 else ""


def wants_items(case: Mapping[str, Any], skip: frozenset[str] = frozenset()) -> bool:
    """품목을 읽을 건인가. 주문 아닌 건, 품목·수량이 모두 「하지 않는 일」이면 부르지 않는다."""
    return case.get("kind") != "other" and not {"item", "qty"} <= skip


def case_basis(
    text: str, case: Mapping[str, Any], code: str, sources: Sources
) -> reading.ItemBasis:
    """그 건의 줄과 그 거래처로 만든 품목 읽기의 근거."""
    start, end = span_of(case, lines_of(text))
    return item_basis("\n".join(lines_of(text)[start - 1 : end]), code, sources)


def read_lines(
    principal: Principal,
    text: str,
    case: Mapping[str, Any],
    code: str,
    *,
    sources: Sources,
    trail: reading.Trail,
) -> tuple[reading.Reading, reading.ItemBasis]:
    """품목 읽기: 그 건의 줄과 그 거래처의 맥락만 보낸다."""
    start, end = span_of(case, lines_of(text))
    basis = case_basis(text, case, code, sources)
    answer = reading.read_items(principal, text, first=start, last=end, basis=basis, trail=trail)
    return answer, basis


def draft_of(
    text: str,
    case: Mapping[str, Any],
    answer: Mapping[str, Any] | None,
    known: Known,
    basis: reading.ItemBasis | None,
    received: Received,
    code: str | None = None,
) -> Draft:
    """건 읽기의 건 하나와 품목 답(없으면 None)을 대조해 초안을 낸다. `code` 는 고른 거래처."""
    if basis is not None:
        known = replace(
            known,
            shown=basis.candidates.codes,
            cut=basis.candidates.cut,
            context=basis.context,
        )
    if answer is not None:
        said = code_of(text, case, known, received) if code is None else code
        known = with_found(known, answer, said)
    return check(text, case, answer, known, received)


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
    call = reading.ONCE if once else reading.CASE
    cases, first = read_first(
        principal,
        text,
        received=received,
        sources=sources,
        once=once,
        trail=trail(call),
    )
    if cases.answer is None:
        return Bundle(failures=(cases.failure,), details=(cases.detail,))
    drafts: list[Draft] = []
    failures: list[str] = []
    details: list[str] = []
    answers: list[tuple[Mapping[str, Any], Mapping[str, Any] | None]] = []
    for case in cases.answer["cases"]:
        known = known_for(case, sources, sender_codes)
        code = code_of(text, case, known, received)
        basis, answer = None, None
        if first and code == once:
            basis, answer = first, case
        elif wants_items(case):
            items, basis = read_lines(
                principal,
                text,
                case,
                code,
                sources=sources,
                trail=trail(reading.ITEMS),
            )
            answer = items.answer
            if answer is None:
                failures.append(items.failure)
                details.append(items.detail)
        drafts.append(draft_of(text, case, answer, known, basis, received))
        answers.append((case, answer))
    return Bundle(tuple(drafts), tuple(failures), tuple(details), tuple(answers))
