"""직원 확인함 화면과 API(`/t/<slug>/…`)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

from django import forms
from django.db import transaction
from django.http import (
    HttpRequest,
    HttpResponse,
    HttpResponseRedirect,
    JsonResponse,
    QueryDict,
)
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils import timezone
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import current_tenant
from sandcorp_kit.documents.errors import RenderFailed
from sandcorp_kit.perm.check import Allowed, check, current_principal

from accounts.access import member_api, member_page
from connector import snapshots, writes
from orders import ai, dispatch, parser, reference, report, services
from orders.models import FlowSettings, Handoff, Message, Paste, Printout


class PasteForm(forms.Form):
    text = forms.CharField(label="받은 글", widget=forms.Textarea(attrs={"rows": 6}), strip=True)


@dataclass
class Card:
    """확인 전 한 건을 그리는 데 쓰는 값."""

    message: Message
    draft: parser.Draft
    duplicates: dict[int, list[parser.DupRow]] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)
    missing: set[str] = field(default_factory=set)
    answers: list[Answer] = field(default_factory=list)


@dataclass(frozen=True)
class Answer:
    """배송 문의에 답할 정보(읽기 전용): 주문, 배송일, 회차."""

    order: str
    delivery: str
    round: str


def _number(raw: str) -> parser.Number | None:
    try:
        return parser.number(raw) if raw.strip() else None
    except ValueError:
        return None


def _edits(post: QueryDict) -> services.Edits:
    kind = post.get("kind", "other")
    count = int(post.get("lines", "0") or 0)
    return services.Edits(
        kind=kind if kind in parser.KIND_LABEL else "other",  # type: ignore[arg-type]
        customer=post.get("customer") or None,
        lines=[
            services.LineEdit(
                code=post.get(f"code-{i}") or None,
                qty=_number(post.get(f"qty-{i}", "")),
                unit=post.get(f"unit-{i}", "").strip() or None,
            )
            for i in range(min(count, 20))
        ],
        delivery_date=post.get("delivery_date", ""),
        note=post.get("note", "").strip(),
        selected_links=post.getlist("link"),
        dup_ok={i: post.getlist(f"dup-{i}") for i in range(min(count, 20))},
    )


@dataclass
class Group:
    """붙여넣은 묶음 하나: 확인 전·보류 건과 버린 건."""

    paste: Paste
    cards: list[Card] = field(default_factory=list)
    dropped: list[Message] = field(default_factory=list)


def _md(ymd: str) -> str:
    return parser.md(ymd) if ymd else "—"


def _groups(ref: parser.Reference, failed: Card | None = None) -> list[Group]:
    rows = services.ledger_rows()
    picks = dispatch.picks()
    groups: dict[str, Group] = {}
    for message in Message.objects.filter(state__in=Message.OPEN).select_related("paste"):
        if failed and failed.message.pk == message.pk:
            card = failed
        else:
            card = Card(message, services.current_draft(message))
        card.duplicates = {d.line: d.rows for d in parser.find_duplicates(ref, card.draft, rows)}
        if card.draft.kind == "inquiry":
            by_id = {r.id: r for r in rows}
            card.answers = [
                Answer(
                    link.summary,
                    _md(by_id[link.id].delivery_date),
                    dispatch.round_of(by_id[link.id], picks) or "—",
                )
                for link in card.draft.links
                if link.id in by_id
            ]
        groups.setdefault(message.paste_id, Group(message.paste)).cards.append(card)
    dropped = Message.objects.filter(paste_id__in=groups, state=Message.State.SKIPPED)
    for message in dropped:
        groups[message.paste_id].dropped.append(message)
    return list(groups.values())


def _page(
    request: HttpRequest,
    form: PasteForm,
    failed: Card | None = None,
    status: int = 200,
    notice: str = "",
) -> HttpResponse:
    ref = reference.current()
    groups = _groups(ref, failed)
    context = {
        "tenant": current_tenant(),
        "flow": FlowSettings.current(),
        "can_manage": isinstance(check(current_principal(request), "member.manage"), Allowed),
        "form": form,
        "groups": groups,
        "open_count": sum(len(g.cards) for g in groups),
        "failed": failed,
        "ref": ref,
        "kinds": parser.KIND_LABEL,
        "decided": Message.objects.exclude(state__in=Message.OPEN)
        .select_related("excel_write")
        .order_by("-decided_at")[:20],
        "median": services.median_seconds_per_message(),
        "snapshot": snapshots.last_read(),
        "mismatches": snapshots.mismatch_count(),
        "notice": notice,
    }
    return render(request, "orders/inbox.html", context, status=status)


@member_page("orders.paste")
def inbox(request: HttpRequest, slug: str) -> HttpResponse:
    form = PasteForm(request.POST or None)
    if request.method == "POST" and not FlowSettings.current().enabled:
        return _page(request, PasteForm(), status=409)
    if request.method == "POST" and form.is_valid():
        assert request.user.is_authenticated
        paste = services.receive_paste(form.cleaned_data["text"], request.user)
        ai.suggest(paste, current_principal(request))
        return HttpResponseRedirect(request.path, status=303)
    return _page(request, form, status=400 if request.method == "POST" else 200)


STEPS = {
    "skip": services.skip,
    "hold": services.hold,
    "restore": services.restore,
    "resend": writes.resend,
    "manual": writes.manual,
}


@member_page("orders.confirm")
def decide(request: HttpRequest, slug: str, message_id: str) -> HttpResponse:
    message = get_object_or_404(Message, pk=message_id)
    back = reverse("orders:inbox", kwargs={"slug": slug})
    if request.method != "POST":
        return HttpResponseRedirect(back)
    assert request.user.is_authenticated
    try:
        action = request.POST.get("action")
        if action in STEPS:
            STEPS[action](message.pk, request.user)
        else:
            with transaction.atomic():
                services.confirm(message.pk, _edits(request.POST), request.user)
                writes.enqueue(message.pk)
    except services.AlreadyDecided:
        return HttpResponseRedirect(back, status=303)
    except (writes.StillWriting, writes.NotOpen) as e:
        return _page(request, PasteForm(), status=409, notice=str(e))
    except parser.MissingFields as e:
        draft = services.apply_edits(services.current_draft(message), _edits(request.POST))
        card = Card(
            message,
            draft,
            errors=[m["msg"] for m in e.missing],
            missing={m["field"] for m in e.missing},
        )
        return _page(request, PasteForm(), failed=card, status=400)
    return HttpResponseRedirect(back, status=303)


def _tab_context(request: HttpRequest, items: object) -> dict[str, object]:
    can_manage = isinstance(check(current_principal(request), "member.manage"), Allowed)
    return {"tenant": current_tenant(), "can_manage": can_manage, "items": items}


@member_page("orders.paste")
def handoffs(request: HttpRequest, slug: str) -> HttpResponse:
    items = Handoff.objects.exclude(to="접수 확인").select_related("message")[:100]
    return render(request, "orders/handoffs.html", _tab_context(request, items))


@member_page("orders.paste")
def prices(request: HttpRequest, slug: str) -> HttpResponse:
    ref = reference.current()
    rows = [r for r in services.ledger_rows() if parser.needs_price(r)]
    items = [(parser.row_summary(ref, r), parser.row_origin(r)) for r in rows]
    return render(request, "orders/prices.html", _tab_context(request, items))


def _day(raw: str | None) -> date:
    try:
        return date.fromisoformat(raw or "")
    except ValueError:
        return timezone.localdate(now())


@member_page("orders.paste")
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
        return HttpResponseRedirect(f"{back}?day={day.isoformat()}", status=303)
    context = _tab_context(request, None) | {
        "board": dispatch.board(day),
        "rounds": dispatch.ROUNDS,
    }
    return render(request, "orders/dispatch.html", context)


@member_page("orders.paste")
def printout(request: HttpRequest, slug: str, printout_id: int) -> HttpResponse:
    p = get_object_or_404(Printout, pk=printout_id)
    context = _tab_context(request, p.rows) | {"printout": p, "earlier": dispatch.earlier(p)}
    return render(request, "orders/printout.html", context)


@member_page("member.manage")
def report_page(request: HttpRequest, slug: str) -> HttpResponse:
    context = _tab_context(request, None) | {
        "r": report.build(report.month_of(request.GET.get("month")))
    }
    return render(request, "orders/report.html", context)


@member_page("member.manage")
def report_pdf(request: HttpRequest, slug: str) -> HttpResponse:
    r = report.build(report.month_of(request.GET.get("month")))
    try:
        body = report.pdf(r, current_tenant().name)
    except RenderFailed:
        return HttpResponse("PDF 를 만들지 못했습니다. 잠시 뒤 다시 받으세요.", status=503)
    response = HttpResponse(body, content_type="application/pdf")
    response["Content-Disposition"] = f'attachment; filename="report-{r.month:%Y-%m}.pdf"'
    return response


@member_api("orders.read")
def api_pastes(request: HttpRequest, slug: str) -> HttpResponse:
    items = [
        {"id": p.id, "text": p.text, "pasted_at": p.pasted_at.isoformat()}
        for p in Paste.objects.all()[:100]
    ]
    return JsonResponse({"items": items})


@member_api("orders.read")
def api_messages(request: HttpRequest, slug: str) -> HttpResponse:
    items = [
        {
            "id": m.id,
            "paste": m.paste_id,
            "text": m.text,
            "state": m.state,
            "kind": m.draft.get("kind"),
            "decided_at": m.decided_at.isoformat() if m.decided_at else None,
        }
        for m in Message.objects.all()[:200]
    ]
    return JsonResponse({"items": items})
