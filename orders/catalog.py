"""테넌트 기준 자료의 자료형과 거래처·품목의 표시. DB·AI·Django 를 모른다."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from functools import cached_property
from typing import Any

from connector.common_model import EXTRA_PREFIX, OLD_COLUMNS


@dataclass(frozen=True)
class Customer:
    code: str
    name: str
    contact: str = ""
    phone: str = ""
    extra: tuple[tuple[str, str], ...] = ()  # 고객사가 정한 추가 칸 (이름, 값)
    address: str = ""

    def value(self, key: str) -> str:
        """추가 칸 값. 칸이 없으면 빈 글."""
        return next((value for name, value in self.extra if name == key), "")

    @property
    def base(self) -> str:
        return re.sub(r"\(.*?\)", "", self.name).strip()


@dataclass(frozen=True)
class Pack:
    per: int
    piece: str


@dataclass(frozen=True)
class Product:
    code: str
    name: str
    spec: str
    unit: str
    price: int | None = None
    aliases: tuple[str, ...] = ()
    pack: Pack | None = None


@dataclass(frozen=True)
class Vague:
    pattern: str
    candidates: tuple[str, ...]
    why: str


@dataclass(frozen=True)
class Reference:
    """테넌트 하나의 기준 자료."""

    customers: tuple[Customer, ...] = ()
    products: tuple[Product, ...] = ()
    vague: tuple[Vague, ...] = ()
    twin_key: str = ""  # 동명 구분 역할의 추가 칸 이름. 지정이 없으면 빈 글
    owner_key: str = ""  # 넘길 담당자 역할의 추가 칸 이름

    @cached_property
    def shared_names(self) -> frozenset[str]:
        """거래처 둘 이상이 쓰는 이름."""
        counted = Counter(norm(c.name) for c in self.customers)
        return frozenset(name for name, count in counted.items() if count > 1)

    def shares_name(self, c: Customer) -> bool:
        return norm(c.name) in self.shared_names

    def twin(self, c: Customer | None) -> str:
        """그 거래처를 동명과 가르는 값 — 화면에 보이는 값의 규칙은 여기 하나다(#404).
        동명 구분 역할의 칸, 역할이 없으면 동명일 때만 주소."""
        if c is None:
            return ""
        if self.twin_key:
            return c.value(self.twin_key)
        return c.address if self.shares_name(c) else ""

    def owner(self, c: Customer | None) -> str:
        """그 거래처의 넘길 담당자."""
        return c.value(self.owner_key) if c and self.owner_key else ""

    def customer(self, code: str | None) -> Customer | None:
        return next((c for c in self.customers if c.code == code), None)

    def product(self, code: str | None) -> Product | None:
        return next((p for p in self.products if p.code == code), None)

    def pack(self, code: str | None) -> Pack | None:
        found = self.product(code)
        return found.pack if found else None


def norm(value: str | None) -> str:
    return re.sub(r"\s+", "", value or "").lower()


def customer_label(ref: Reference, c: Customer | None) -> str:
    """거래처 표시 줄 「이름 · 동명 구분 값 · 전화」. 빈 것은 뺀다."""
    return " · ".join(filter(None, (c.name, ref.twin(c), c.phone))) if c else ""


def short_customer_label(ref: Reference, c: Customer) -> str:
    """이름만으로 가려지면 이름, 동명이면 `customer_label`."""
    return customer_label(ref, c) if ref.shares_name(c) else c.name


def apart(ref: Reference, c: Customer | None) -> str:
    """배차표에서 이름 뒤에 붙이는 동명 구분 — 확인 화면의 `short_customer_label` 그대로,
    그 표시까지 같은 거래처가 있으면 코드를 더한다. 이름이 하나뿐이면 빈 글."""
    if c is None or not ref.shares_name(c):
        return ""
    label = short_customer_label(ref, c)
    if any(o.code != c.code and customer_label(ref, o) == label for o in ref.customers):
        label = f"{label} · {c.code}"
    return label.removeprefix(c.name)


def product_label(p: Product | None) -> str:
    return f"{p.code} {p.name} {p.spec}/{p.unit}" if p else ""


def md(ymd: str) -> str:
    """ISO 날짜(때가 붙어도)는 「4/15」, 손으로 쓴 글(장부 배송일)은 그대로(#376)."""
    try:
        day = date.fromisoformat(ymd[:10])
    except ValueError:
        return ymd
    return f"{day.month}/{day.day}"


def match_customers(ref: Reference, name: str) -> list[Customer]:
    n = re.sub(r"(씨|님|사장님|사장)$", "", norm(name))
    if not n:
        return []
    hits = [c for c in ref.customers if n in (norm(c.name), norm(c.base), norm(c.contact))]
    if not hits:
        hits = [c for c in ref.customers if norm(c.name).startswith(n) and len(n) >= 2]
    return hits


PHONE = re.compile(r"(?<![\d-])0\d{1,2}[- .]?\d{3,4}[- .]?\d{4}(?![\d-])")


def _customer(row: Mapping[str, Any]) -> Customer:
    pairs: list[tuple[str, object]] = [
        *(row.get("extra") or {}).items(),
        *(
            (key.removeprefix(EXTRA_PREFIX), value)
            for key, value in row.items()
            if key.startswith(EXTRA_PREFIX)
        ),
        *((name, row.get(old)) for old, name in OLD_COLUMNS.items()),
    ]
    extra: dict[str, str] = {}
    for name, value in pairs:
        if value:
            extra.setdefault(str(name), str(value))
    return Customer(
        extra=tuple(extra.items()),
        **{k: str(row.get(k) or "") for k in ("code", "name", "contact", "phone", "address")},
    )


def reference_from_dict(data: Mapping[str, Any]) -> Reference:
    """`{"customers": [...], "products": [...], "vague": [...], "roles": {...}}` → Reference.

    거래처 줄의 추가 칸은 `"extra": {이름: 값}`, `extra:<이름>` 키, 옛 키(`OLD_COLUMNS`)로 받는다.
    `roles` 는 `{"twin": 추가 칸 이름, "owner": 추가 칸 이름}` 이고 없어도 된다.
    """

    def product(p: Mapping[str, Any]) -> Product:
        pack = p.get("pack")
        return Product(
            code=str(p["code"]),
            name=str(p["name"] or ""),
            spec=str(p.get("spec") or ""),
            unit=str(p["unit"] or ""),
            price=int(p["price"]) if p.get("price") is not None else None,
            aliases=tuple(str(a) for a in p.get("aliases") or ()),
            pack=Pack(int(pack["per"]), str(pack["piece"])) if pack else None,
        )

    roles = data.get("roles") or {}
    return Reference(
        customers=tuple(_customer(c) for c in data.get("customers", [])),
        twin_key=str(roles.get("twin") or ""),
        owner_key=str(roles.get("owner") or ""),
        products=tuple(product(p) for p in data.get("products", [])),
        vague=tuple(
            Vague(str(v["pattern"]), tuple(map(str, v.get("candidates") or ())), str(v["why"]))
            for v in data.get("vague", [])
        ),
    )
