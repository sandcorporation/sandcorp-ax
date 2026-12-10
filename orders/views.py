"""주문 흐름의 화면(`/t/<slug>/…`): 단가 확인, 배차표, 출력한 배차표."""

from __future__ import annotations

from datetime import date

from django.db import transaction
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils import timezone
from sandcorp_kit.core.clock import now

from accounts.access import member_page
from connector import snapshots
from intake import shell
from intake.models import Printout
from orders import dispatch, parser, reference, services
from orders.flow import qty_text


@member_page("intake.paste")
def prices(request: HttpRequest, slug: str) -> HttpResponse:
    ref = reference.current()
    rows = [r for r in services.ledger_rows() if parser.needs_price(r)]
    items = [
        {
            "who": parser.row_customer_label(ref, r),
            "what": f"{parser.row_item_label(ref, r)} {qty_text(r.qty)}{r.unit or ''}",
            "origin": parser.row_origin(r),
        }
        for r in rows
    ]
    return render(
        request, "orders/prices.html", shell.context(request, "review") | {"items": items}
    )


def _day(raw: str | None) -> date:
    try:
        return date.fromisoformat(raw or "")
    except ValueError:
        return timezone.localdate(now())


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
        back = reverse("orders:dispatch", kwargs={"slug": slug})
        shell.notify(request, "회차를 저장했습니다.")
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
