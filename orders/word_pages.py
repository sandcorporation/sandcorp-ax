"""단어지도 화면(`/t/<slug>/words/`): 말을 찾아 고치고 지우고, 한 거래처의 말을 전체로 올린다."""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urlencode

from django.core.paginator import Paginator
from django.db.models import Q, QuerySet
from django.http import Http404, HttpRequest, HttpResponse, HttpResponseRedirect
from django.shortcuts import render

from accounts.access import member_page
from accounts.notices import notify
from intake import flows, shell
from orders import wordmap
from orders.draft import key_of
from orders.models import Customer, Product, Word

PAGE_SIZE = 100
SCOPE = "flow.manage"


@dataclass(frozen=True)
class Shown:
    """화면의 한 줄."""

    id: str
    word: str
    kind: str
    kind_label: str
    code: str
    name: str  # 코드의 이름 — 기준 자료에 없으면 빈 글
    item: str  # 단위 줄의 품목 코드와 이름
    item_name: str
    ratio: str
    customer: str  # 빈 글이면 전체
    customer_name: str
    source: str
    promotable: bool


def search(query: str, products: dict[str, str], customers: dict[str, str]) -> QuerySet[Word]:
    """지우지 않은 말. 검색어가 있으면 말·코드·거래처와 그 이름 가운데 하나라도 든 줄만."""
    found = Word.objects.filter(deleted=False).order_by("key", "customer", "id")
    key = key_of(query)
    if not key:
        return found
    items = [c for c, name in products.items() if key in key_of(name)]
    buyers = [c for c, name in customers.items() if key in key_of(name)]
    named = Q(kind__in=(Word.Kind.ITEM, Word.Kind.CUSTOMER))
    return found.filter(
        Q(key__contains=key)
        | (named & Q(code__icontains=query))
        | Q(item__icontains=query)
        | Q(customer__icontains=query)
        | Q(kind=Word.Kind.ITEM, code__in=items)
        | Q(kind=Word.Kind.CUSTOMER, code__in=buyers)
        | Q(item__in=items)
        | Q(customer__in=buyers)
    )


def _shown(row: Word, products: dict[str, str], customers: dict[str, str]) -> Shown:
    master = customers if row.kind == Word.Kind.CUSTOMER else products
    unit = row.kind == Word.Kind.UNIT
    return Shown(
        id=row.pk,
        word=row.word,
        kind=row.kind,
        kind_label=Word.Kind(row.kind).label,
        code=row.code,
        name="" if unit else master.get(row.code, ""),
        item=row.item,
        item_name=products.get(row.item, ""),
        ratio=f"{row.ratio:g}" if row.ratio is not None else "",
        customer=row.customer,
        customer_name=customers.get(row.customer, ""),
        source=Word.Source(row.source).label,
        promotable=wordmap.can_promote(row),
    )


def _ratio(raw: str) -> float | None:
    try:
        return float(raw.replace(",", "").strip())
    except ValueError:
        return None


def _live(word_id: str) -> Word:
    row = None if "\x00" in word_id else Word.objects.filter(pk=word_id, deleted=False).first()
    if row is None:
        raise Http404
    return row


@member_page(SCOPE)
def words(request: HttpRequest, slug: str) -> HttpResponse:
    request.ax_flow = flows.find("orders")  # type: ignore[attr-defined]
    products = dict(Product.objects.values_list("code", "name"))
    customers = dict(Customer.objects.values_list("code", "name"))
    query = request.GET.get("q", "").replace("\x00", "").strip()[:100]
    number = request.GET.get("page", "")
    kept = {k: v for k, v in (("q", query), ("page", number)) if v}
    here = f"{request.path}?{urlencode(kept)}" if kept else request.path
    act, picked = request.GET.get("act", ""), request.GET.get("w", "")
    errors: dict[str, str] = {}
    typed: dict[str, str] = {}
    if request.method == "POST":
        act = request.POST.get("action", "")
        row = _live(request.POST.get("id", ""))
        if act == "delete":
            ids = list(search(query, products, customers).values_list("pk", flat=True))
            at = ids.index(row.pk) if row.pk in ids else len(ids)
            wordmap.remove(row.pk)
            spot = next((f"w-{x}" for x in ids[at + 1 : at + 2]), "words")
            notify(request, f"「{row.word}」 지움", focus=spot)
        elif act == "promote" and wordmap.can_promote(row):
            wordmap.promote(row)
            notify(request, f"「{row.word}」 전체로 올림", focus=f"w-{row.pk}")
        elif act == "edit":
            typed = {k: request.POST.get(k, "").replace("\x00", "") for k in ("word", "code")}
            typed["ratio"] = request.POST.get("ratio", "")[:32]
            try:
                kept_id = wordmap.edit(
                    row, word=typed["word"], code=typed["code"], ratio=_ratio(typed["ratio"])
                )
            except wordmap.Invalid as e:
                errors, picked = {e.field: str(e)}, row.pk
            else:
                notify(request, f"「{typed['word'].strip()}」 고침", focus=f"w-{kept_id}")
        else:
            raise Http404
        if not errors:
            return HttpResponseRedirect(here, status=303)
    page = Paginator(search(query, products, customers), PAGE_SIZE).get_page(number)
    context = shell.context(request, "words") | {
        "q": query,
        "page": page,
        "rows": [_shown(row, products, customers) for row in page],
        "empty": not Word.objects.filter(deleted=False).exists(),
        "here": here,
        "joined": f"{here}&" if kept else f"{here}?",
        "act": act,
        "picked": picked,
        "errors": errors,
        "typed": typed,
        "back": request.GET.get("back", ""),
        "items": products.items() if act == "edit" else (),
        "buyers": customers.items() if act == "edit" else (),
    }
    # 검색·쪽 넘김 뒤에는 결과 수로. 동작·확인 상자 뒤에는 그 줄이 초점을 갖는다.
    if not (context["toast"] or act or picked or context["back"]):
        context["focus"] = "count" if {"q", "page"} & request.GET.keys() else ""
    return render(request, "orders/words.html", context, status=400 if errors else 200)
