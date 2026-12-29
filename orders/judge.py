"""같음·새 거래처 갈래(명세 #215 5절)와 제안 묶기(7절) — DB·Django 를 부르지 않는 순수 함수.

AI 는 받은 글에서 이름·전화·주소를 뽑고 근거 문장을 쓸 뿐이고, 갈래는 여기서 정한다.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import TypedDict

from accounts import korean
from intake.text import norm
from orders import catalog as parser

SENDER_MEMORY = timedelta(days=90)


@dataclass(frozen=True)
class Party:
    """받은 글에서 뽑은 거래처 칸."""

    name: str = ""
    phone: str = ""
    address: str = ""


@dataclass(frozen=True)
class Ordered:
    """주문 사본의 한 줄: 누가 어떤 품목을 언제."""

    customer: str
    product: str
    on: str = ""  # YYYY-MM-DD


@dataclass(frozen=True)
class Confirmed:
    """같은 보낸 이의 건이 확정된 거래처와 날."""

    customer: str
    on: date


class Candidate(TypedDict):
    code: str
    name: str
    reasons: list[str]


@dataclass(frozen=True)
class Verdict:
    candidates: list[Candidate]  # 비어 있으면 새 거래처
    reasons: list[str]  # 새 거래처의 근거

    @property
    def same(self) -> bool:
        return bool(self.candidates)


def digits(phone: str) -> str:
    return re.sub(r"\D", "", phone)


_HONORIFIC = re.compile(r"(씨|님|사장님|사장)$")


def name_key(name: str) -> str:
    """정규화 이름: 공백·대소문자·존칭을 지운다."""
    return _HONORIFIC.sub("", norm(name))[:100]


def find_phone(text: str) -> str:
    found = parser.PHONE.search(text)
    return found[0] if found else ""


def _md(ymd: str) -> str:
    return ymd[5:10]


def judge(
    ref: parser.Reference,
    party: Party,
    *,
    products: Collection[str] = (),
    ordered: Sequence[Ordered] = (),
    history: Sequence[Confirmed] = (),
    today: date,
) -> Verdict:
    """기존 거래처와 같은가. 셋 중 하나면 후보다.

    1. 전화(숫자만)가 같다.
    2. 이름이 맞고(`match_customers`) 주문 사본에 그 거래처의 같은 품목 주문이 있다.
    3. 90일 안에 같은 보낸 이의 건이 그 거래처로 확정됐다.

    2 로 후보가 생기면 이름이 같은 다른 거래처도 함께 보여 고르게 한다.
    """
    reasons: dict[str, list[str]] = {}
    phone = digits(party.phone)
    if phone:
        for c in ref.customers:
            if digits(c.phone) == phone:
                reasons.setdefault(c.code, []).append(
                    f"전화 {party.phone}{korean.i(party.phone)} {c.code}{korean.gwa(c.code)} 같음"
                )
    named = parser.match_customers(ref, party.name)
    with_item: set[str] = set()
    for c in named:
        same_item = [o for o in ordered if o.customer == c.code and o.product in products]
        if not same_item:
            continue
        last = max(same_item, key=lambda o: o.on)
        product = ref.product(last.product)
        what = f"{product.name if product else last.product} 주문 있음"
        reasons.setdefault(c.code, []).append(
            f"이름 같음 · {_md(last.on)} {what}".replace("  ", " ")
        )
        with_item.add(c.code)
    if with_item:
        for c in named:
            if c.code not in with_item:
                reasons.setdefault(c.code, []).append("이름 같음")
    recent: dict[str, date] = {}
    for h in history:
        if today - h.on <= SENDER_MEMORY:
            recent[h.customer] = max(h.on, recent.get(h.customer, h.on))
    for code, on in recent.items():
        if ref.customer(code):
            reasons.setdefault(code, []).append(
                f"{_md(on.isoformat())} 같은 보낸 이의 건이 {code} 로 확정됨"
            )
    candidates: list[Candidate] = []
    for code, why in reasons.items():
        found = ref.customer(code)
        assert found is not None
        candidates.append({"code": code, "name": found.name, "reasons": why})
    if candidates:
        return Verdict(candidates, [])
    new = []
    if phone:
        new.append("전화가 장부에 없음")
    new.append("이름은 같지만 같은 품목 주문이 없음" if named else "이름이 장부에 없음")
    return Verdict([], new)


@dataclass(frozen=True)
class OpenProposal:
    id: str
    name_key: str
    phone: str  # 숫자만


def bundle_into(key: str, phone: str, others: Sequence[OpenProposal]) -> str | None:
    """묶을 열린 제안: 정규화 이름이 같고, 전화가 둘 다 있으면 같아야 한다.

    `others` 는 먼저 볼 차례대로 — 전화까지 같은 것이 있으면 그것이 먼저다.
    """
    phone = digits(phone)
    fits = [
        o for o in others if o.name_key == key and (not phone or not o.phone or o.phone == phone)
    ]
    exact = [o for o in fits if phone and o.phone == phone]
    found = next(iter(exact or fits), None)
    return found.id if found else None
