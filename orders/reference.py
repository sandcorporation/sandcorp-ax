"""테넌트 기준 자료 ↔ `orders.catalog.Reference`."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from django.db import models, transaction

from connector import mapping
from connector.common_model import FIELDS
from connector.models import ColumnMap
from orders import catalog, suggest, wordmap
from orders.catalog import Reference, reference_from_dict
from orders.draft import key_of
from orders.models import Customer, Product, VagueWord, Word


def current() -> Reference:
    """문맥 테넌트의 기준 자료. 거래처 추가 칸의 역할은 장부 맞춤에서 온다."""
    roles = mapping.customer_roles()
    return Reference(
        twin_key=roles.get(ColumnMap.Role.TWIN, ""),
        owner_key=roles.get(ColumnMap.Role.OWNER, ""),
        customers=tuple(
            catalog.Customer(
                code=c.code,
                name=c.name,
                contact=c.contact,
                phone=c.phone,
                extra=tuple(c.extra.items()),
                address=c.address,
            )
            for c in Customer.objects.all()
        ),
        products=tuple(
            catalog.Product(
                code=p.code,
                name=p.name,
                spec=p.spec,
                unit=p.unit,
                price=p.price,
                aliases=tuple(p.aliases),
                pack=catalog.Pack(p.pack_per, p.pack_piece) if p.pack_per else None,
            )
            for p in Product.objects.all()
        ),
        vague=tuple(
            catalog.Vague(v.pattern, tuple(v.candidates), v.why) for v in VagueWord.objects.all()
        ),
    )


def _sheet_words(ref: Reference) -> list[tuple[str, str]]:
    """올린 단가표의 다른 이름 → 단어지도 전체 층(옛 열에도 그대로 쓴다)."""
    return [(word, p.code) for p in ref.products for word in p.aliases]


def _create_customer(c: catalog.Customer) -> None:
    Customer.objects.create(
        code=c.code,
        name=c.name,
        contact=c.contact,
        phone=c.phone,
        address=c.address[: Customer._meta.get_field("address").max_length],
        extra=dict(c.extra),
    )


def _create_word(row: Mapping[str, Any]) -> None:
    """`{kind, word, code, customer?, item?, ratio?, source?}` — 출처가 없으면 직원이 올린 말."""
    Word.objects.create(
        kind=row["kind"],
        word=row["word"],
        key=key_of(row["word"]),
        code=row["code"],
        customer=row.get("customer", ""),
        item=row.get("item", ""),
        ratio=row.get("ratio"),
        source=row.get("source", Word.Source.STAFF),
    )


@transaction.atomic
def replace(data: dict[str, Any]) -> Reference:
    """문맥 테넌트의 기준 자료를 JSON 꼴 자료로 통째로 바꾼다.

    `words` 칸이 있으면 단어지도도 그것(과 단가표의 다른 이름)으로 통째로 바꾸고, 없으면 쌓인
    말을 그대로 둔다.
    """
    ref = reference_from_dict(data)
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
    if "words" in data:
        Word.objects.all().delete()
        for row in data["words"]:
            _create_word(row)
    wordmap.set_sheet(_sheet_words(ref))
    return ref


def row_problem(part: str, key: str, values: Mapping[str, Any]) -> str:
    """사본 한 줄을 거래처·품목 표에 담지 못하는 까닭(담을 수 있으면 빈 글)."""
    model: type[models.Model] | None = {"customers": Customer, "products": Product}.get(part)
    if model is None:
        return ""
    labels = {f.name: f.label for f in FIELDS[part]} | {"code": "코드"}
    for name, value in {**values, "code": key}.items():
        if name not in labels or name in ("address", "aliases", "price") or value is None:
            continue  # 주소는 잘라 담고, 다른 이름은 길이 한도가 없다
        limit = model._meta.get_field(name).max_length or 0  # type: ignore[union-attr]
        if len(str(value)) > limit:
            return f"{labels[name]}: {limit}자를 넘는 값"
    price = values.get("price")
    if part == "products" and price is not None and not 0 <= price < 2**31:
        return f"{labels['price']}: 범위를 벗어난 값 「{price}」"
    return ""


@transaction.atomic
def replace_part(part: str, rows: list[dict[str, Any]]) -> None:
    """거래처(`customers`)나 품목(`products`) 한쪽만 바꾼다 — 도우미가 읽은 사본에서.

    전에 없던 코드는 부르는 말 제안 일감을 남긴다(`orders.suggest`)."""
    ref = reference_from_dict({part: rows})
    if part == "customers":
        known = set(Customer.objects.values_list("code", flat=True))
        Customer.objects.all().delete()
        for c in ref.customers:
            _create_customer(c)
        suggest.queue(Word.Kind.CUSTOMER, [c.code for c in ref.customers if c.code not in known])
    elif part == "products":
        known = set(Product.objects.values_list("code", flat=True))
        Product.objects.all().delete()
        for p in ref.products:
            Product.objects.create(
                code=p.code, name=p.name, spec=p.spec, unit=p.unit, price=p.price,
                aliases=list(p.aliases),
                pack_per=p.pack.per if p.pack else None,
                pack_piece=p.pack.piece if p.pack else "",
            )  # fmt: skip
        wordmap.set_sheet(_sheet_words(ref))
        suggest.queue(Word.Kind.ITEM, [x.code for x in ref.products if x.code not in known])
    else:
        raise ValueError(part)
