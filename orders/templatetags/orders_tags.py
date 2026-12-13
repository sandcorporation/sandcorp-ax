from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import date

from django import template
from django.utils.html import format_html

from orders import draft as drafting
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
def unbroken(text: str, word: str) -> str:
    """글 안의 `word`(전화번호)가 좁은 칸에서 붙임표마다 꺾이지 않게 감싼다."""
    head, found, tail = text.partition(word) if word else (text, "", "")
    if not found:
        return text
    return format_html('{}<span style="white-space: nowrap">{}</span>{}', head, word, tail)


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


@register.filter
def quote_of(evidence: Mapping[str, list[drafting.Source]] | str, name: str) -> list[str]:
    """그 칸의 원문 인용들. 옛 초안에는 근거 칸이 없다(빈 글이 온다)."""
    found = evidence.get(name, []) if isinstance(evidence, Mapping) else []
    return list(dict.fromkeys(s.quote for s in found if s.quote))


@register.filter
def named(questions: list[drafting.Question] | str | None, name: str) -> list[drafting.Question]:
    """옛 초안에는 물음이 없다 — `for`·`if` 태그에서는 None, 그 밖에는 빈 글이 온다."""
    return [q for q in questions if q.name == name] if isinstance(questions, list) else []


@register.filter
def amount(option: str) -> tuple[str, str]:
    """수량 보기(「3박스」 — `orders.check` 가 만든 글)를 (수, 단위)로."""
    found = re.match(r"([0-9.]+)(.*)", option)
    return (found[1], found[2]) if found else (option, "")


@register.filter
def quiet(why: str) -> bool:
    return why == drafting.GREETING
