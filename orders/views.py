"""주문 흐름의 화면(`/t/<slug>/…`): 확인 카드의 거래처, 단가 확인, 배차표, 출력한 배차표."""

from __future__ import annotations

from datetime import date
from urllib.parse import urlencode

from django.db import transaction
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils import timezone
from sandcorp_kit.core.clock import now
from sandcorp_kit.perm.check import current_principal

from accounts import korean
from accounts.access import member_page
from accounts.notices import notify
from connector import snapshots
from connector.models import Snapshot
from intake import flows, shell
from intake import services as intake_services
from intake import views as intake_views
from intake.models import LedgerEntry, Message, Printout
from orders import customers, dispatch, ledger_writes
from orders import prices as order_prices
from orders.models import Customer
from proposals.services import CONFIRM_SCOPE, WRITE_SCOPE
from proposals.transitions import Refusal, Rejected, State

# 「같음」 단추들 → 고른 거래처 코드가 담긴 칸
MATCH_STEPS = {"same": "candidate", "other": "other", "sameas": "same_code"}


@member_page("intake.confirm")
def customer(request: HttpRequest, slug: str, message_id: str) -> HttpResponse:
    """확인 카드의 거래처 부분: 같음·다른 거래처·새 거래처, 등록 초안의 단추들."""
    try:
        return _customer_step(request, message_id)
    except flows.Stale:  # 단계까지 함께 되돌린 뒤다
        return intake_views.stale(request, message_id)


def _customer_step(request: HttpRequest, message_id: str) -> HttpResponse:
    message = get_object_or_404(Message.objects.select_related("paste"), pk=message_id)
    flow = flows.of(message)
    request.ax_flow = flow  # type: ignore[attr-defined]
    inbox = shell.flow_url("inbox", flow)
    back = f"{inbox}?m={message.pk}"
    proposal = customers.of(message.pk)
    if request.method != "POST":
        return HttpResponseRedirect(back, status=303)
    assert request.user.is_authenticated
    by = request.user
    scopes = [s for s in (CONFIRM_SCOPE, WRITE_SCOPE) if shell.can(request, s)]

    late = ""  # 건이 그 사이 정해져 주문 칸을 못 남긴 까닭
    mark = intake_services.sent_mark(message.pk, request.POST)
    step = request.POST.get("step", "")
    unmapped = customers.unmapped_fields()  # 화면에 칸이 없는 것은 초안 값을 그대로 둔다
    values = {
        name: request.POST.get(name, "").strip()[:200]
        for name in customers.FIELDS
        if name not in unmapped
    }

    def keep() -> None:
        """화면의 주문 칸도 함께 왔다(ax.js) — 거래처를 맞추기 전에 남긴다(#378).
        제안을 잠근 채 부른다. 폼이 본 초안이 지금과 다르면 `flows.Stale`."""
        nonlocal late
        if "kind" not in request.POST:
            return
        try:
            intake_services.rework(message.pk, request.POST, "keep")
        except intake_services.AlreadyDecided as e:  # 정한 건은 거래처만 맞춘다
            late = intake_views.LATE[e.args[0]]

    def done(text: str, url: str = back, focus: bool | str = True) -> HttpResponse:
        if late:  # 고친 값이 안 들어갔다 — 알리고 그 건을 보여 준다
            return intake_views.decided(request, message, f"{text.rstrip('.')} · {late}")
        notify(request, text, focus=focus)
        return HttpResponseRedirect(url, status=303)

    def accepted() -> None:
        """받아들인 전이 바로 뒤(`keep=`): 주문 칸을 남기고, 같은 폼이 한 번 더 오면 알아보게
        적는다(#395)."""
        keep()
        assert proposal is not None
        intake_services.mark_sent(
            LedgerEntry.Action.PROPOSAL_MOVED,
            by,
            {"sent": mark, "late": late},
            data__proposal=proposal.pk,
        )

    def succeeded() -> HttpResponse:
        """누른 단추가 받아들여졌을 때의 알림 — 두 번 보낸 둘째도 같은 것을 받는다."""
        if step in MATCH_STEPS:
            found = Customer.objects.get(code=request.POST.get(MATCH_STEPS[step], ""))
            return done(f"맞춤 끝 · {found.name}({found.code})")
        if step == "new":  # 폼이 접힌 화면 아래에 있다
            return done("등록 초안을 만들었습니다.", focus="customer")
        if step == "discard":
            return done("새 거래처와 묶인 주문을 버렸습니다.", inbox)
        code = values["code"]
        if step == "write":
            return done(f"코드 {code}{korean.eul(code)} 장부에 쓰는 중입니다.")
        return done(f"코드 {code}{korean.i(code)} 장부에 보이면 맞춥니다.")

    def turned_down(form: customers.Form, status: int | None = None) -> HttpResponse:
        """거절되는 길은 모두 여기를 지난다(#391·#392): 주문 칸은 [확인] 처럼 폼이 본 초안이
        지금과 같으면 남기고, 아니면 못 남겼다고 알린다. `status` 가 있으면 폼을 다시 그린다.
        방금 받아들인 것과 같은 폼이면 거절 대신 그 결과를 알린다(#395)."""
        nonlocal late
        try:
            with transaction.atomic():
                customers.lock(message.pk)  # 판단과 같은 차례(제안 → 건)
                first = intake_services.sent_before(LedgerEntry.Action.PROPOSAL_MOVED, by, mark)
                if first is None:
                    keep()
        except flows.Stale:
            return done(f"{form.alert} · {intake_views.STALE}")
        if first is not None:
            late = first.data["late"]
            return succeeded()
        if late or status is None:
            return done(form.alert)
        request.ax_customer = form  # type: ignore[attr-defined]
        return intake_views.page_at(request, message_id, status)

    def rejected(result: Rejected, posted: dict[str, str]) -> HttpResponse:
        if result.refusal == Refusal.ALREADY:  # 먼저 누른 사람이 있다 — 거래처 칸이 없을 수 있다
            return turned_down(customers.Form(head=result.reason))
        if result.refusal == Refusal.DUPLICATE_CODE:
            return turned_down(customers.Form({"code": result.reason}, posted=posted), 409)
        status = 403 if result.refusal == Refusal.FORBIDDEN else 409
        return turned_down(customers.Form(head=result.reason, posted=posted), status)

    if proposal is None:  # 연 뒤에 거래처 칸이 없어졌다
        return turned_down(customers.Form(head="거래처 판단이 이미 끝났습니다"))
    if step in MATCH_STEPS:
        field = MATCH_STEPS[step]
        found = Customer.objects.filter(code=request.POST.get(field, "")).first()
        if found is None:
            return turned_down(customers.Form({field: "거래처를 고르세요"}), 400)
        if result := customers.match(
            proposal.pk,
            found.code,
            by=by,
            scopes=scopes,
            keep=accepted,
            principal=current_principal(request),
        ):
            return rejected(result, {})
        return succeeded()
    if step == "new":
        if result := customers.new(proposal.pk, by=by, scopes=scopes, keep=accepted):
            return rejected(result, {})
        return succeeded()
    if step == "discard":
        try:
            result = customers.discard(
                proposal.pk, by=by, scopes=scopes, keep=accepted, post=request.POST
            )
        except flows.Missing:
            unseen = {flows.SEEN_MISSED: "남은 줄을 확인해 주세요."}
            return turned_down(customers.Form(unseen), 400)
        if result:
            return rejected(result, {})
        return succeeded()
    if step not in ("write", "later"):
        return HttpResponse(status=400)
    if WRITE_SCOPE not in scopes:
        return turned_down(customers.Form(head="거래처 장부 쓰기 권한 없음"), 403)
    if step == "write" and not customers.has_helper():
        return turned_down(customers.Form(head="도우미 없음", posted=values), 409)
    # 이미 넘어간 제안은 칸을 보지 않는다 — 전이가 「이미 …」로 답한다.
    if proposal.state in (State.PROPOSED, State.DRAFT) and (
        errors := customers.check_fields(proposal.pk, values)
    ):
        return turned_down(customers.Form(errors, posted=values), 400)
    send = ledger_writes.write if step == "write" else ledger_writes.register_later
    if result := send(proposal.pk, values, by=by, scopes=scopes, keep=accepted):
        return rejected(result, values)
    return succeeded()


def _price_taken(
    request: HttpRequest, before: list[order_prices.Item], line_id: str, price: int
) -> None:
    """넣은 결과를 알리고, 초점을 단가가 빈 다음 줄(없으면 목록 제목)로 보낸다."""
    at = next((i for i, x in enumerate(before) if x.id == line_id), len(before))
    label = "".join(f"{x.customer} · {x.item} " for x in before[at : at + 1])
    spot = next((f"p-{x.id}" for x in before[at + 1 :] if x.sending is None), "prices")
    notify(request, f"{label}단가 {price:,}원 넣음", focus=spot)


@member_page("intake.paste")
def prices(request: HttpRequest, slug: str) -> HttpResponse:
    error, status = "", 200
    if request.method == "POST":
        line_id, raw = request.POST.get("id", ""), request.POST.get("price", "").replace(",", "")
        if not raw.strip().isdigit() or int(raw) <= 0:
            error, status = "단가는 0보다 큰 원 단위 숫자로 넣습니다.", 400
        else:
            before = order_prices.items()
            try:
                order_prices.set_price(line_id, int(raw))
            except order_prices.NotPriceable:
                error, status = "그 줄에 단가를 넣을 수 없습니다. 목록을 새로 열어 봅니다.", 409
            else:
                _price_taken(request, before, line_id, int(raw))
                return HttpResponseRedirect(
                    reverse("orders:prices", kwargs={"slug": slug}), status=303
                )
    no_column = order_prices.no_price_column()
    context = shell.context(request, "review") | {
        "no_column": no_column,
        "can_map": no_column and shell.can(request, "flow.manage"),
        "items": order_prices.items(),
        "unwritten": order_prices.unwritten(),
        "copy": Snapshot.objects.select_related("uploaded_by").filter(sheet="products").first(),
        "error": "" if no_column else error,
    }
    return render(request, "orders/prices.html", context, status=status)


def _day(raw: str | None) -> date:
    try:
        return date.fromisoformat(raw or "")
    except ValueError:
        return dispatch.next_day(timezone.localdate(now()))


def _saved_text(saved: dispatch.Saved) -> str:
    """저장 알림: 어느 회차로 몇 줄을 옮겼는지, 기사는 몇 줄, 빠진 줄은 그 줄만."""
    by_round: dict[str, int] = {}
    for value in saved.moved.values():
        label = value or "미정"
        by_round[label] = by_round.get(label, 0) + 1
    parts = []
    if by_round:
        moved = ", ".join(f"{label}{korean.ro(label)} {n}줄" for label, n in by_round.items())
        parts.append(f"{moved} 옮겼습니다.")
    if saved.drivers:
        parts.append(f"기사 {saved.drivers}줄을 저장했습니다.")
    if saved.missing:
        parts.append(_missing_text(saved.missing))
    return " ".join(parts) or "바뀐 것이 없습니다."


def _missing_text(missing: list[str]) -> str:
    return f"{len(missing)}줄은 그 사이 배차표에서 빠져 저장하지 않았습니다. 나머지는 저장했습니다."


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
        saved = dispatch.Saved({}, 0, [])
        try:
            with transaction.atomic():
                saved = dispatch.save(day, choices, names, request.user)
                if action.startswith("print:"):
                    p = dispatch.print_round(day, action.removeprefix("print:"), request.user)
                    to = reverse("orders:printout", kwargs={"slug": slug, "printout_id": p.pk})
                    if saved.missing:
                        notify(request, _missing_text(saved.missing))
                    return HttpResponseRedirect(to, status=303)
        except dispatch.NotARound:
            return HttpResponse(status=400)
        except dispatch.NothingToLoad as empty:
            dispatch.save(day, choices, names, request.user)  # 고른 회차·기사는 남긴다
            back = reverse("orders:dispatch", kwargs={"slug": slug})
            query = urlencode({"day": day.isoformat(), "round": str(empty), "empty": str(empty)})
            return HttpResponseRedirect(f"{back}?{query}", status=303)
        back = reverse("orders:dispatch", kwargs={"slug": slug})
        notify(request, _saved_text(saved))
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
