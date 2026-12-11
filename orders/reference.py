"""테넌트 기준 자료 ↔ 해석기 `Reference`."""

from __future__ import annotations

from typing import Any

from django.db import transaction

from orders import parser
from orders.models import Customer, Product, VagueWord


def current() -> parser.Reference:
    """문맥 테넌트의 기준 자료."""
    return parser.Reference(
        customers=tuple(_from_old_columns(c) for c in Customer.objects.all()),
        products=tuple(
            parser.Product(
                code=p.code,
                name=p.name,
                spec=p.spec,
                unit=p.unit,
                price=p.price,
                aliases=tuple(p.aliases),
                pack=parser.Pack(p.pack_per, p.pack_piece) if p.pack_per else None,
            )
            for p in Product.objects.all()
        ),
        vague=tuple(
            parser.Vague(v.pattern, tuple(v.candidates), v.why) for v in VagueWord.objects.all()
        ),
    )


def _from_old_columns(c: Customer) -> parser.Customer:
    """임시(#241 에서 걷는다): DB 의 고정 칸을 추가 칸으로 싣는다. 역할은 아직 둘 곳이 없다."""
    values = {"kind": c.kind, "village": c.village, "sales": c.sales}
    return parser.Customer(
        code=c.code,
        name=c.name,
        contact=c.contact,
        phone=c.phone,
        extra=tuple((name, values[old]) for old, name in parser.OLD_COLUMNS.items() if values[old]),
    )


def _create_customer(c: parser.Customer) -> None:
    """임시(#241 에서 걷는다): 추가 칸 중 DB 에 자리가 있는 셋만 고정 칸에 남긴다."""
    Customer.objects.create(
        code=c.code,
        name=c.name,
        contact=c.contact,
        phone=c.phone,
        **{old: c.value(name) for old, name in parser.OLD_COLUMNS.items()},
    )


@transaction.atomic
def replace(data: dict[str, Any]) -> parser.Reference:
    """문맥 테넌트의 기준 자료를 JSON 꼴 자료로 통째로 바꾼다."""
    ref = parser.reference_from_dict(data)
    Customer.objects.all().delete()
    Product.objects.all().delete()
    VagueWord.objects.all().delete()
    for c in ref.customers:
        _create_customer(c)
    for p in ref.products:
        Product.objects.create(
            code=p.code, name=p.name, spec=p.spec, unit=p.unit, price=p.price,
            aliases=list(p.aliases),
            pack_per=p.pack.per if p.pack else None,
            pack_piece=p.pack.piece if p.pack else "",
        )  # fmt: skip
    for i, v in enumerate(ref.vague):
        VagueWord.objects.create(
            position=i, pattern=v.pattern, candidates=list(v.candidates), why=v.why
        )
    return ref


@transaction.atomic
def replace_part(part: str, rows: list[dict[str, Any]]) -> None:
    """거래처(`customers`)나 품목(`products`) 한쪽만 바꾼다 — 도우미가 읽은 사본에서."""
    ref = parser.reference_from_dict({part: rows})
    if part == "customers":
        Customer.objects.all().delete()
        for c in ref.customers:
            _create_customer(c)
    elif part == "products":
        Product.objects.all().delete()
        for p in ref.products:
            Product.objects.create(
                code=p.code, name=p.name, spec=p.spec, unit=p.unit, price=p.price,
                aliases=list(p.aliases),
                pack_per=p.pack.per if p.pack else None,
                pack_piece=p.pack.piece if p.pack else "",
            )  # fmt: skip
    else:
        raise ValueError(part)
