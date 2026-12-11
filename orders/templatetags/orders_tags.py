from __future__ import annotations

from django import template

from orders import parser
from proposals.transitions import STOP_LABELS

register = template.Library()


@register.filter
def customer_label(ref: parser.Reference, code: str | None) -> str:
    return parser.customer_label(ref.customer(code))


@register.filter
def product_label(ref: parser.Reference, code: str | None) -> str:
    return parser.product_label(ref.product(code))


@register.filter
def stop_label(reason: str) -> str:
    """제안이 멈춘 까닭. 정해 둔 값이 아니면 도우미가 보고한 글이다."""
    return STOP_LABELS.get(reason, reason)
