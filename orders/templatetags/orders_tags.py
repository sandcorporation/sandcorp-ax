from __future__ import annotations

from datetime import date

from django import template

from orders import parser
from proposals.transitions import STOP_LABELS

register = template.Library()


@register.filter
def customer_label(ref: parser.Reference, code: str | None) -> str:
    return parser.customer_label(ref, ref.customer(code))


@register.filter
def customer_line(c: parser.Customer, ref: parser.Reference) -> str:
    """거래처를 이미 손에 든 목록용(코드로 다시 찾지 않는다)."""
    return parser.customer_label(ref, c)


@register.filter
def twin_value(ref: parser.Reference, code: str | None) -> str:
    return ref.twin(ref.customer(code))


@register.filter
def product_label(ref: parser.Reference, code: str | None) -> str:
    return parser.product_label(ref.product(code))


@register.filter
def product_name(ref: parser.Reference, code: str | None) -> str:
    product = ref.product(code)
    return product.name if product else ""


@register.filter
def day_label(ymd: str) -> str:
    """「12/13(일)」."""
    return f"{parser.md(ymd)}({'월화수목금토일'[date.fromisoformat(ymd).weekday()]})"


@register.filter
def list_price(ref: parser.Reference, code: str | None) -> int | None:
    """단가표의 참고 단가 — 주문 줄 단가와 따로다."""
    product = ref.product(code)
    return product.price if product else None


@register.filter
def stop_label(reason: str) -> str:
    """제안이 멈춘 까닭. 정해 둔 값이 아니면 도우미가 보고한 글이다."""
    return STOP_LABELS.get(reason, reason)
