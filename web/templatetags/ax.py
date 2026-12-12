"""화면 공통 태그: 디자인 시스템 경로, 원문 강조."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from django import template
from django.utils.html import escape
from django.utils.safestring import SafeString, mark_safe

register = template.Library()

DESIGN_VERSION = "v0.8.0"  # scripts/design/fetch.py 로 받은 판(web/static/design/<판>)


@register.simple_tag
def design(path: str) -> str:
    return f"/assets/design/{DESIGN_VERSION}/{path}"


@register.filter
def highlight(text: str, phrases: Iterable[str] | None) -> SafeString:
    """원문에서 초안 값의 근거 구절을 `<mark class="hl">` 로 감싼다(겹치면 앞 것)."""
    text = str(text or "")
    spans: list[tuple[int, int]] = []
    for phrase in phrases or ():
        if not phrase:
            continue
        at = text.find(phrase)
        while at >= 0:
            end = at + len(phrase)
            if all(end <= s or at >= e for s, e in spans):
                spans.append((at, end))
                break
            at = text.find(phrase, at + 1)
    out: list[str] = []
    pos = 0
    for start, end in sorted(spans):
        out.append(escape(text[pos:start]))
        out.append(f'<mark class="hl">{escape(text[start:end])}</mark>')
        pos = end
    out.append(escape(text[pos:]))
    return mark_safe("".join(out))


@register.filter
def initial(name: str) -> str:
    return str(name or "?")[:1]


@register.filter
def tab_items(nav: Iterable[Any]) -> list[Any]:
    """390px 아래 탭에 올리는 메뉴 셋: 업무 고르기 묶음을 뺀 앞 세 항목(나머지는 서랍)."""
    items = [i for g in nav for i in g.items if i.key != "flow"]
    return items[:3]


@register.filter
def sc(bound: Any) -> SafeString:
    """폼 칸을 디자인 시스템 입력으로(select 는 sc-select, 나머지는 sc-input)."""
    widget = bound.field.widget
    css = "sc-select" if getattr(widget, "input_type", "") == "select" else "sc-input"
    attrs = {"class": css}
    if bound.errors:
        attrs |= {"aria-invalid": "true", "aria-describedby": f"{bound.auto_id}-e"}
        # 첫 오류 칸으로 초점(base.html `data-focus`) — 긴 화면에서도 오류가 보인다(#323)
        if next(n for n in bound.form.fields if n in bound.form.errors) == bound.name:
            attrs["data-focus"] = ""
    return mark_safe(str(bound.as_widget(attrs=attrs)))


@register.filter
def kind(bound: Any) -> str:
    """칸 꼴: check(체크칸 하나)·many(체크칸 여럿)·field."""
    name = type(bound.field.widget).__name__
    return {"CheckboxInput": "check", "CheckboxSelectMultiple": "many"}.get(name, "field")
