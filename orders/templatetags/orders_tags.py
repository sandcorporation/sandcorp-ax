from __future__ import annotations

from django import template

from orders import parser

register = template.Library()


@register.filter
def customer_label(ref: parser.Reference, code: str | None) -> str:
    return parser.customer_label(ref.customer(code))


@register.filter
def product_label(ref: parser.Reference, code: str | None) -> str:
    return parser.product_label(ref.product(code))
