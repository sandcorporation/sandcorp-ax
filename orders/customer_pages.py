"""거래처 화면(`/t/<slug>/customers/…`): 장부 거래처 사본의 목록과 상세. 읽기 전용이다."""

from __future__ import annotations

import re

from django.core.paginator import Paginator
from django.db.models import CharField, F, Func, Q, QuerySet, Value
from django.db.models.functions import Lower
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import render
from django.urls import reverse

from accounts.access import member_page
from connector import mapping
from connector.models import ColumnMap, Snapshot
from intake import flows, shell
from intake.models import Handoff, Message
from intake.text import norm
from orders import customers, reference, services
from orders.catalog import md
from orders.flow import qty_text
from orders.ledger import row_item_label
from orders.models import Customer

PAGE_SIZE = 100
EMPTY_CELL = "사본에 값 없음"
NO_COLUMN = "장부에 열 없음"
RECENT = 20  # 상세의 주문·건·넘길 일마다 보이는 줄 수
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
    key = norm(query)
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
    context["copy"] = _customer_copy()
    return render(request, "orders/customers.html", context)


def _customer_copy() -> Snapshot | None:
    return Snapshot.objects.select_related("uploaded_by").filter(sheet="customers").first()


def _day(value: str) -> str:
    """「4/14」. 빈칸은 「—」, 장부에 날짜 아닌 글이 있으면 그 글."""
    try:
        return md(value) or "—"
    except ValueError:
        return value


def recent_orders(code: str) -> list[dict[str, str]]:
    """장부에서 그 거래처의 줄, 받은 날이 늦은 것부터."""
    mine = (r for r in services.ledger_rows() if r.customer_code == code)
    ref = reference.current()
    return [
        {
            "received": _day(r.received_at),
            "qty": f"{qty_text(r.qty)}{r.unit}",
            "item": row_item_label(ref, r),  # 원문 줄 전체가 아니라 품목 이름
            "delivery": _day(r.delivery_date),
            "round": r.seq or "—",
        }
        for r in sorted(mine, key=lambda r: r.received_at, reverse=True)[:RECENT]
    ]


def recent_cases(code: str) -> list[dict[str, object]]:
    """그 거래처 코드를 단 건, 늦게 받은 것부터."""
    found = Message.objects.filter(customer_code=code).select_related("paste")
    cases: list[dict[str, object]] = []
    for m in found.order_by("-paste__pasted_at", "-position")[:RECENT]:
        flow = flows.of(m)
        cases.append(
            {
                "m": m,
                "url": shell.case_url(m, flow, from_list=True),
                "kind": flow.kind_label(flows.Card(m, m.draft)),
                "summary": flow.headline(m),
            }
        )
    return cases


def fields(customer: Customer) -> list[tuple[str, str, str]]:
    """거래처의 칸: (이름, 값, 역할 이름). 추가 칸은 전부, 목록과 같은 차례."""
    mapped = mapping.customer_extra_names()
    names = sorted(customer.extra) if mapped is None else mapped
    roles = {name: ColumnMap.Role(role).label for role, name in mapping.customer_roles().items()}
    fixed = [
        ("이름", customer.name),
        ("코드", customer.code),
        ("전화", customer.phone),
        ("주소", customer.address),
        ("담당자", customer.contact),
    ]
    unmapped = customers.unmapped_fields()
    keys = {"전화": "phone", "주소": "address"}

    def shown(label: str, value: str) -> str:
        if value:
            return value
        return NO_COLUMN if keys.get(label) in unmapped else EMPTY_CELL

    return [(label, shown(label, value), "") for label, value in fixed] + [
        (name, customer.extra.get(name) or EMPTY_CELL, roles.get(name, "")) for name in names
    ]


@member_page("intake.paste")
def customer_detail(request: HttpRequest, slug: str, code: str) -> HttpResponse:
    """사본의 거래처 하나. 사본에서 빠진 코드는 남은 건·넘길 일만, 그것도 없으면 404."""
    if "\x00" in code:
        raise Http404
    request.ax_flow = flows.find("orders")  # type: ignore[attr-defined]
    customer = Customer.objects.filter(code=code).first()
    cases = recent_cases(code)
    # 넘길 일 목록에 없는 것은 여기서도 뺀다(갈 줄이 없다).
    handoffs = list(Handoff.objects.filter(customer_code=code).exclude(to=Handoff.ACK)[:RECENT])
    if customer is None and not cases and not handoffs:
        raise Http404
    context = shell.context(
        request, "directory", title=f"{customer.name} {code}" if customer else code
    ) | {
        "crumb_section": "거래처",
        "crumb_section_url": reverse("orders:customers", kwargs={"slug": slug}),
        "code": code,
        "customer": customer,
        "cases": cases,
        "handoffs": handoffs,
    }
    if customer:
        context |= {"fields": fields(customer), "orders": recent_orders(code)}
    context["copy"] = _customer_copy()
    return render(request, "orders/customer_detail.html", context)
