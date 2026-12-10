"""주문 흐름의 화면(`/t/<slug>/…`): 단가 확인, 배차표, 출력한 배차표."""

from __future__ import annotations

from datetime import date
from urllib.parse import urlencode

from django.db import transaction
from django.http import Http404, HttpRequest, HttpResponse, HttpResponseRedirect
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils import timezone
from sandcorp_kit.core.clock import now

from accounts.access import member_page
from connector import snapshots
from intake import shell
from intake.models import Printout
from orders import dispatch
from orders import prices as order_prices


@member_page("intake.paste")
def prices(request: HttpRequest, slug: str) -> HttpResponse:
    error, status = "", 200
    if request.method == "POST":
        line_id, raw = request.POST.get("id", ""), request.POST.get("price", "").replace(",", "")
        if not raw.strip().isdigit() or int(raw) <= 0:
            error, status = "단가는 0보다 큰 원 단위 숫자로 넣습니다.", 400
        else:
            try:
                order_prices.set_price(line_id, int(raw))
            except order_prices.NotPriceable:
                error, status = "그 줄에 단가를 넣을 수 없습니다. 목록을 새로 열어 봅니다.", 409
            else:
                return HttpResponseRedirect(
                    reverse("orders:prices", kwargs={"slug": slug}), status=303
                )
    context = shell.context(request, "review") | {
        "items": order_prices.items(),
        "unwritten": order_prices.unwritten(),
        "error": error,
    }
    return render(request, "orders/prices.html", context, status=status)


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
        names = {
            key.removeprefix("driver-"): str(value)
            for key, value in request.POST.items()
            if key.startswith("driver-")
        }
        action = request.POST.get("action", "")
        try:
            with transaction.atomic():
                dispatch.choose(day, choices, request.user)
                dispatch.name_drivers(day, names, request.user)
                if action.startswith("print:"):
                    p = dispatch.print_round(day, action.removeprefix("print:"), request.user)
                    to = reverse("orders:printout", kwargs={"slug": slug, "printout_id": p.pk})
                    return HttpResponseRedirect(to, status=303)
        except dispatch.NotARound:
            return HttpResponse(status=400)
        except dispatch.NotOnBoard as missing:
            raise Http404 from missing
        except dispatch.NothingToLoad as empty:
            dispatch.choose(day, choices, request.user)  # 고른 회차·기사는 남긴다
            dispatch.name_drivers(day, names, request.user)
            back = reverse("orders:dispatch", kwargs={"slug": slug})
            query = urlencode({"day": day.isoformat(), "round": str(empty), "empty": str(empty)})
            return HttpResponseRedirect(f"{back}?{query}", status=303)
        back = reverse("orders:dispatch", kwargs={"slug": slug})
        shell.notify(request, "회차·기사를 저장했습니다.")
        query = f"day={day.isoformat()}&round={request.POST.get('round', '')}"
        return HttpResponseRedirect(f"{back}?{query}", status=303)
    board = dispatch.board(day)
    keys = [*dispatch.ROUNDS, dispatch.UNSET]
    picked = request.GET.get("round")
    if picked not in keys:
        picked = next((r for r in keys if board.of(r)), dispatch.ROUNDS[0])
    chips = [(r, r or "미정", len(board.of(r))) for r in keys if r or board.of(r)]
    context = shell.context(request, "output") | {
        "board": board,
        "rounds": dispatch.ROUNDS,
        "chips": chips,
        "picked": picked,
        "lines": board.of(picked),
        "printouts": [p for p in board.printouts if p.group == picked],
        "copy": snapshots.last_read(),
        "empty": request.GET.get("empty") if request.GET.get("empty") in dispatch.ROUNDS else "",
    }
    return render(request, "orders/dispatch.html", context)


@member_page("intake.paste")
def printout(request: HttpRequest, slug: str, printout_id: int) -> HttpResponse:
    p = get_object_or_404(Printout, pk=printout_id, flow=dispatch.FLOW)
    context = shell.context(request, "output", title="배차표 출력") | {
        "items": p.rows,
        "printout": p,
        "earlier": dispatch.earlier(p),
    }
    return render(request, "orders/printout.html", context)
