"""직원 확인함 화면과 API(`/t/<slug>/…`). 건마다 그릴 칸·확인은 테넌트가 고른 흐름이 맡는다."""

from __future__ import annotations

from dataclasses import dataclass, field

from django import forms
from django.db import transaction
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect, JsonResponse
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from sandcorp_kit.core.context import current_tenant
from sandcorp_kit.documents.errors import RenderFailed
from sandcorp_kit.perm.check import Allowed, check, current_principal

from accounts.access import member_api, member_page
from connector import snapshots, writes
from connector.models import Write
from intake import ai, flows, report, services
from intake.models import FlowSettings, Handoff, Message, Paste


class PasteForm(forms.Form):
    text = forms.CharField(label="받은 글", widget=forms.Textarea(attrs={"rows": 6}), strip=True)


@dataclass
class Group:
    """붙여넣은 묶음 하나: 확인 전·보류 건과 버린 건."""

    paste: Paste
    cards: list[flows.Card] = field(default_factory=list)
    dropped: list[Message] = field(default_factory=list)


def _groups(flow: flows.Flow, failed: flows.Card | None = None) -> list[Group]:
    messages = list(
        Message.objects.filter(state__in=Message.OPEN, paste__flow=flow.key).select_related("paste")
    )
    groups: dict[str, Group] = {}
    for card in flow.cards(messages, failed):
        message = card.message
        groups.setdefault(message.paste_id, Group(message.paste)).cards.append(card)
    dropped = Message.objects.filter(paste_id__in=groups, state=Message.State.SKIPPED)
    for message in dropped:
        groups[message.paste_id].dropped.append(message)
    return list(groups.values())


def tab_context(request: HttpRequest, items: object) -> dict[str, object]:
    """탭 줄이 있는 화면의 공통 값(흐름 화면도 쓴다)."""
    can_manage = isinstance(check(current_principal(request), "member.manage"), Allowed)
    return {
        "tenant": current_tenant(),
        "can_manage": can_manage,
        "items": items,
        "flow_tabs": flows.current().tabs,
    }


def _page(
    request: HttpRequest,
    form: PasteForm,
    failed: flows.Card | None = None,
    status: int = 200,
    notice: str = "",
) -> HttpResponse:
    flow = flows.current()
    groups = _groups(flow, failed)
    context = tab_context(request, None) | {
        "flow": FlowSettings.current(),
        "flow_def": flow,
        "form": form,
        "groups": groups,
        "open_count": sum(len(g.cards) for g in groups),
        "failed": failed,
        "kinds": flow.kinds,
        "decided": Message.objects.exclude(state__in=Message.OPEN)
        .select_related("excel_write", "paste")
        .order_by("-decided_at")[:20],
        "open_writes": list(
            Write.objects.filter(status__in=writes.OPEN)
            .select_related("message__paste")
            .order_by("message__decided_at")
        ),
        "median": services.median_seconds_per_message(),
        "snapshot": snapshots.last_read(),
        "mismatches": snapshots.mismatch_count(),
        "notice": notice,
        **flow.page_context(),
    }
    return render(request, "intake/inbox.html", context, status=status)


@member_page("intake.paste")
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


@member_page("intake.confirm")
def decide(request: HttpRequest, slug: str, message_id: str) -> HttpResponse:
    message = get_object_or_404(Message.objects.select_related("paste"), pk=message_id)
    back = reverse("intake:inbox", kwargs={"slug": slug})
    if request.method != "POST":
        return HttpResponseRedirect(back)
    assert request.user.is_authenticated
    try:
        action = request.POST.get("action")
        if action == "manual" and request.POST.get("sure") != "1":
            notice = "확인 단계를 거치지 않아 닫지 않았습니다."
            return _page(request, PasteForm(), status=400, notice=notice)
        if action in STEPS:
            STEPS[action](message.pk, request.user)
        elif action and action != "confirm":
            with transaction.atomic():
                locked = Message.objects.select_for_update().get(pk=message.pk)
                if locked.state not in Message.OPEN:
                    raise services.AlreadyDecided(locked.state)
                if not flows.of(message).rework(locked, request.POST, action):
                    return HttpResponse(status=400)
        else:
            with transaction.atomic():
                services.confirm(message.pk, request.POST, request.user)
                writes.enqueue(message.pk)
    except services.AlreadyDecided:
        return HttpResponseRedirect(back, status=303)
    except (writes.StillWriting, writes.NotOpen, writes.Duplicated) as e:
        return _page(request, PasteForm(), status=409, notice=str(e))
    except flows.Missing as e:
        card = flows.of(message).failed_card(message, request.POST, e)
        return _page(request, PasteForm(), failed=card, status=400)
    return HttpResponseRedirect(back, status=303)


@member_page("intake.paste")
def handoffs(request: HttpRequest, slug: str) -> HttpResponse:
    if request.method == "POST":
        assert request.user.is_authenticated
        raw = request.POST.get("id", "")
        handoff = get_object_or_404(Handoff, pk=int(raw) if raw.isdigit() else 0)
        services.mark_handoff_done(handoff.pk, request.user)
        return HttpResponseRedirect(request.path, status=303)
    shown = Handoff.objects.exclude(to="접수 확인").select_related("message", "done_by")
    done = shown.exclude(done_at=None).order_by("-done_at")
    items = [*shown.filter(done_at=None)[:100], *done[:50]]
    return render(request, "intake/handoffs.html", tab_context(request, items))


@member_page("member.manage")
def report_page(request: HttpRequest, slug: str) -> HttpResponse:
    context = tab_context(request, None) | {
        "r": report.build(report.month_of(request.GET.get("month")))
    }
    return render(request, "intake/report.html", context)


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


@member_api("intake.read")
def api_pastes(request: HttpRequest, slug: str) -> HttpResponse:
    items = [
        {"id": p.id, "text": p.text, "pasted_at": p.pasted_at.isoformat()}
        for p in Paste.objects.all()[:100]
    ]
    return JsonResponse({"items": items})


@member_api("intake.read")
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
