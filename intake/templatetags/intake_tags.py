from __future__ import annotations

from typing import Any

from django import template

from intake import flows
from intake.models import Message

register = template.Library()


@register.filter
def get(mapping: dict[Any, Any] | None, key: Any) -> Any:
    if not mapping:
        return None
    return mapping.get(key, mapping.get(str(key)))


@register.filter
def seconds(value: float | None) -> str:
    if value is None:
        return "—"
    minutes, sec = divmod(round(value), 60)
    return f"{minutes}분 {sec}초" if minutes else f"{sec}초"


@register.filter
def summary(message: Message) -> str:
    """흐름이 정한 한 줄 요약(누구·무엇이 앞에)."""
    return flows.of(message).summary(message)
