"""거래처 화면(`/t/<slug>/customers/…`): 장부 거래처 사본을 찾아본다. 읽기 전용이다."""

from __future__ import annotations

import re

from django.core.paginator import Paginator
from django.db.models import CharField, F, Func, Q, QuerySet, Value
from django.db.models.functions import Lower
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import render

from accounts.access import member_page
from connector import mapping
from connector.models import Snapshot
from intake import flows, shell
from orders import parser
from orders.models import Customer

PAGE_SIZE = 100
EXTRA_COLUMNS = 5  # 목록에 보이는 추가 칸 수
PHONE_DIGITS = 4  # 검색어의 숫자가 이만큼은 돼야 전화로 찾는다


def _without(field: str, pattern: str) -> Func:
    """DB 에서 `field` 의 `pattern`(정규식)에 맞는 글자를 모두 뺀 값."""
    return Func(
        F(field),
        Value(pattern),
        Value(""),
        Value("g"),
        function="regexp_replace",
        output_field=CharField(),
    )


def search(query: str) -> QuerySet[Customer]:
    """코드 차례의 거래처. 검색어가 있으면 아래 하나라도 맞는 곳만:
    이름·담당자 부분(빈칸·대소문자 무시), 코드 앞(대소문자 무시), 전화 숫자 부분."""
    found = Customer.objects.order_by("code")
    if not query:
        return found
    key = parser.norm(query)
    match = Q(name_key__contains=key) | Q(contact_key__contains=key) | Q(code__istartswith=query)
    digits = re.sub(r"[^0-9]", "", query)
    if len(digits) >= PHONE_DIGITS:
        match |= Q(phone_key__contains=digits)
    return found.alias(
        name_key=Lower(_without("name", r"\s+")),
        contact_key=Lower(_without("contact", r"\s+")),
        phone_key=_without("phone", "[^0-9]"),
    ).filter(match)


def extra_columns() -> list[str]:
    """목록에 보일 추가 칸 이름. 장부 맞춤이 있으면 열 글자 차례, 없으면(기준 자료만 넣은 고객사)
    거래처를 코드 차례로 훑어 처음 나온 차례(한 거래처 안에서는 가나다 차례)."""
    mapped = mapping.customer_extra_names()
    if mapped is not None:
        return mapped[:EXTRA_COLUMNS]
    names: dict[str, None] = {}
    for extra in Customer.objects.order_by("code").values_list("extra", flat=True).iterator():
        names.update(dict.fromkeys(sorted(extra)))
        if len(names) >= EXTRA_COLUMNS:
            break
    return list(names)[:EXTRA_COLUMNS]


@member_page("intake.paste")
def customer_list(request: HttpRequest, slug: str) -> HttpResponse:
    request.ax_flow = flows.find("orders")  # type: ignore[attr-defined]
    query = request.GET.get("q", "").replace("\x00", "").strip()[:100]
    context = shell.context(request, "directory") | {"empty": not Customer.objects.exists()}
    if context["empty"]:
        context["can_map"] = shell.can(request, "flow.manage")
    else:
        page = Paginator(search(query), PAGE_SIZE).get_page(request.GET.get("page"))
        columns = extra_columns()
        context |= {
            "q": query,
            "page": page,
            "columns": columns,
            "rows": [(c, [(name, c.extra.get(name, "")) for name in columns]) for c in page],
            # 검색·쪽 넘김 뒤에는 결과 수로, 검색어를 지운 뒤에는 검색 칸으로 초점이 간다.
            "focus": "q"
            if "cleared" in request.GET
            else ("count" if {"q", "page"} & request.GET.keys() else ""),
        }
    context["copy"] = Snapshot.objects.filter(sheet="customers").first()
    return render(request, "orders/customers.html", context)


@member_page("intake.paste")
def customer_detail(request: HttpRequest, slug: str, code: str) -> HttpResponse:
    """거래처 상세의 주소. 화면은 아직 없다."""
    raise Http404
