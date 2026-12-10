"""주문 흐름의 화면(`/t/<slug>/…`): 단가 확인, 배차표, 출력한 배차표."""

from __future__ import annotations

from datetime import date
from urllib.parse import urlencode

from django.db import transaction
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils import timezone
from sandcorp_kit.core.clock import now

from accounts.access import member_page
from intake.models import Printout
from intake.views import tab_context
from orders import dispatch, parser, reference, services


@member_page("intake.paste")
def prices(request: HttpRequest, slug: str) -> HttpResponse:
    ref = reference.current()
    rows = [r for r in services.ledger_rows() if parser.needs_price(r)]
    items = [(parser.row_summary(ref, r), parser.row_origin(r)) for r in rows]
    return render(request, "orders/prices.html", tab_context(request, items))


def _day(raw: str | None) -> date:
    try:
        return date.fromisoformat(raw or "")
    except ValueError:
        return dispatch.next_day(timezone.localdate(now()))


@member_page("intake.paste")
def dispatch_board(request: HttpRequest, slug: str) -> HttpResponse:
    source = request.POST if request.method == "POST" else request.GET
    day = _day(source.get("day"))
    if request.method == "POST":
        assert request.user.is_authenticated
        choices = {
            key.removeprefix("round-"): str(value)
            for key, value in request.POST.items()
            if key.startswith("round-")
        }
        action = request.POST.get("action", "")
        try:
            with transaction.atomic():
                dispatch.choose(day, choices, request.user)
                if action.startswith("print:"):
                    p = dispatch.print_round(day, action.removeprefix("print:"), request.user)
                    to = reverse("orders:printout", kwargs={"slug": slug, "printout_id": p.pk})
                    return HttpResponseRedirect(to, status=303)
        except dispatch.NotARound:
            return HttpResponse(status=400)
        except dispatch.NothingToLoad as empty:
            dispatch.choose(day, choices, request.user)  # 고른 회차는 남긴다
            back = reverse("orders:dispatch", kwargs={"slug": slug})
            query = urlencode({"day": day.isoformat(), "empty": str(empty)})
            return HttpResponseRedirect(f"{back}?{query}", status=303)
        back = reverse("orders:dispatch", kwargs={"slug": slug})
        return HttpResponseRedirect(f"{back}?day={day.isoformat()}", status=303)
    context = tab_context(request, None) | {
        "board": dispatch.board(day),
        "rounds": dispatch.ROUNDS,
        "empty": request.GET.get("empty") if request.GET.get("empty") in dispatch.ROUNDS else "",
    }
    return render(request, "orders/dispatch.html", context)


@member_page("intake.paste")
def printout(request: HttpRequest, slug: str, printout_id: int) -> HttpResponse:
    p = get_object_or_404(Printout, pk=printout_id, flow=dispatch.FLOW)
    context = tab_context(request, p.rows) | {"printout": p, "earlier": dispatch.earlier(p)}
    return render(request, "orders/printout.html", context)
