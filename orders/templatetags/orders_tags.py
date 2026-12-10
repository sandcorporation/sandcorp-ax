from __future__ import annotations

from typing import Any

from django import template

from orders import parser

register = template.Library()


@register.filter
def get(mapping: dict[Any, Any] | None, key: Any) -> Any:
    if not mapping:
        return None
    return mapping.get(key, mapping.get(str(key)))


@register.filter
def customer_label(ref: parser.Reference, code: str | None) -> str:
    return parser.customer_label(ref.customer(code))


@register.filter
def product_label(ref: parser.Reference, code: str | None) -> str:
    return parser.product_label(ref.product(code))


@register.filter
def seconds(value: float | None) -> str:
    if value is None:
        return "—"
    minutes, sec = divmod(round(value), 60)
    return f"{minutes}분 {sec}초" if minutes else f"{sec}초"
