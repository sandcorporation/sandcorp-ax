"""직원 확인할 건 화면과 API(`/t/<slug>/…`). 건마다 그릴 칸·확인은 테넌트가 고른 흐름이 맡는다."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from django import forms
from django.db import transaction
from django.db.models import Q
from django.http import Http404, HttpRequest, HttpResponse, HttpResponseRedirect, JsonResponse
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import content_disposition_header
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import current_tenant
from sandcorp_kit.documents.errors import RenderFailed
from sandcorp_kit.perm.check import current_principal

from accounts.access import member_api, member_page
from connector import replies, writes
from connector.jobs import held_sheets
from connector.models import Job, Write
from intake import (
    ai,
    confirming,
    flows,
    mail_settings,
    report,
    retention,
    services,
    shell,
)
from intake.config_flow import ConfigFlow
from intake.models import FlowSettings, Handoff, LedgerEntry, MailHead, Message, Paste
from intake.slack_card import PURGED
from intake.slack_cases import person
from mailgate.reply import CUT_REASON


class PasteForm(forms.Form):
    text = forms.CharField(
        label="받은 글 붙여넣기",
        widget=forms.Textarea(attrs={"rows": 2, "class": "sc-input"}),
        strip=True,
    )


@dataclass
class Row:
    """확인할 건 왼쪽 줄 하나(확인 전·보류 건)."""

    card: flows.Card
    no: int
    name: str
    summary: str
    flags: list[flows.Flag]
    url: str


@dataclass
class Dropped:
    message: Message
    no: int
    name: str
    summary: str


@dataclass
class Group:
    """붙여넣은 묶음 하나: 확인 전·보류 건과 버린 건."""

    paste: Paste
    title: str
    total: int
    rows: list[Row] = field(default_factory=list)
    dropped: list[Dropped] = field(default_factory=list)
    opened: str = ""
    """주소(`?m=`)가 가리킨 버린 건 — 그 묶음의 「버림」을 펼치고 되살리기에 초점."""
    loose: list[str] = field(default_factory=list)
    """어느 건에도 들지 않은 원문 줄."""
    missed: list[str] = field(default_factory=list)
    """`loose` 가운데 빠진 건일 수 있는 줄(#458)."""

    @property
    def done(self) -> int:
        return self.total - len(self.rows) - len(self.dropped)


def _title(flow: flows.Flow, paste: Paste) -> str:
    day = timezone.localtime(paste.pasted_at)
    start = day.replace(hour=0, minute=0, second=0, microsecond=0)
    seq = Paste.objects.filter(
        flow=paste.flow, pasted_at__gte=start, pasted_at__lte=paste.pasted_at
    ).count()
    return f"{flow.batch_prefix}-{day:%m%d}-{seq:02d}"


def _reading_flags(message: Message) -> list[flows.Flag]:
    if message.reading in Message.BUSY:
        return [flows.Flag(message.get_reading_display(), "info")]
    failed = message.reading == Message.Reading.FAILED or message.reading_why
    return [flows.Flag("읽기 실패", "warning")] if failed else []


def _reading_alerts(message: Message) -> list[flows.Alert]:
    if message.reading == Message.Reading.FAILED:
        return [flows.Alert("읽지 못했습니다.", message.reading_why)]
    return [flows.Alert("확인하세요.", message.reading_why)] if message.reading_why else []


def _ai_flags(status: ai.Status | None) -> list[flows.Flag]:
    if status is None:
        return []
    if status.working:
        return [flows.Flag("AI 후보 찾는 중", "info", working=True)]
    return [flows.Flag("AI 후보 없음", "warning")] if status.reason else []


def _summary(flow: flows.Flow, card: flows.Card) -> str:
    """확인할 건 줄의 요약 — 메일로 받은 건은 메일 제목(보낸 이는 줄 제목에 있다). 아직 못 읽은
    건은 원문."""
    unread = card.message.reading in (*Message.BUSY, Message.Reading.FAILED)
    return flows.mail_subject(card.message) or (card.message.text if unread else flow.summary(card))


DROPPED_DAYS = 7
"""모든 건을 버린 묶음도 이 날수 동안 확인함 「버림」에 남는다(그 뒤엔 주소로 가리킬 때만)."""


def _groups(
    flow: flows.Flow,
    failed: flows.Card | None = None,
    ai_status: dict[str, ai.Status] | None = None,
    wanted: str | None = None,
) -> list[Group]:
    messages = list(
        Message.objects.filter(state__in=Message.OPEN, paste__flow=flow.key).select_related("paste")
    )
    ai_status = ai_status if ai_status is not None else {}
    groups: dict[str, Group] = {}
    for card in flow.cards(messages, failed):
        message = card.message
        if message.paste_id not in groups:
            paste = message.paste
            groups[message.paste_id] = Group(paste, _title(flow, paste), paste.messages.count())
        groups[message.paste_id].rows.append(
            Row(
                card,
                message.position + 1,
                flow.title(card),
                _summary(flow, card),
                [
                    *flow.flags(card),
                    *_reading_flags(message),
                    *_ai_flags(ai_status.get(message.pk)),
                ],
                shell.case_url(message, flow, from_list=True),
            )
        )
    skipped = Message.objects.filter(paste__flow=flow.key, state=Message.State.SKIPPED)
    recent = now() - timedelta(days=DROPPED_DAYS)
    pastes = skipped.filter(
        Q(paste_id__in=groups) | Q(decided_at__gte=recent) | Q(pk=wanted or "")
    ).values("paste_id")
    for message in skipped.filter(paste_id__in=pastes).select_related("paste").order_by("position"):
        if message.paste_id not in groups:
            paste = message.paste
            groups[message.paste_id] = Group(paste, _title(flow, paste), paste.messages.count())
        card = flows.Card(message, message.draft)
        group = groups[message.paste_id]
        group.dropped.append(
            Dropped(message, message.position + 1, flow.title(card), _summary(flow, card))
        )
        if message.pk == wanted:
            group.opened = message.pk
    for group in groups.values():
        group.loose = flow.loose(group.paste)
        group.missed = flow.missed(group.paste) if group.loose else []
    return sorted(groups.values(), key=lambda g: g.paste.pasted_at, reverse=True)


def _busy(flow: str) -> dict[str, str]:
    """읽는 중인 건 → 읽기 상태. 화면이 바뀌었는지 보는 값."""
    found = Message.objects.filter(
        paste__flow=flow, state__in=Message.OPEN, reading__in=Message.BUSY
    )
    return dict(found.values_list("pk", "reading"))


def _selected(groups: list[Group], wanted: str | None) -> Row | None:
    rows = [r for g in groups for r in g.rows]
    for row in rows:
        if row.card.message.pk == wanted:
            return row
    pending = [r for r in rows if r.card.message.state == Message.State.PENDING]
    return next(iter(pending or rows), None)


def _page(
    request: HttpRequest,
    form: PasteForm,
    failed: flows.Card | None = None,
    status: int = 200,
    notice: str = "",
    at: str = "",
) -> HttpResponse:
    flow = shell.flow_of(request)
    ai_status = ai.statuses(
        list(Message.objects.filter(state__in=Message.OPEN, paste__flow=flow.key))
    )
    wanted = failed.message.pk if failed else at or request.GET.get("m")
    groups = _groups(flow, failed, ai_status, wanted)
    rows = [r for g in groups for r in g.rows]
    held = sum(1 for r in rows if r.card.message.state == Message.State.HELD)
    current = _selected(groups, wanted)
    dropped = next((x for g in groups for x in g.dropped if x.message.pk == wanted), None)
    if dropped:  # 버린 건의 주소로 왔다 — 다른 건을 대신 보이지 않는다
        current = None
    today = timezone.localdate(now())
    pasted = Paste.objects.filter(flow=flow.key, source=Paste.Source.PASTE)
    mailed = Paste.objects.filter(flow=flow.key, source=Paste.Source.MAIL, pasted_at__date=today)
    last = pasted.first()
    context = shell.context(request, "inbox") | {
        "flow": FlowSettings.current(flow.key),
        "form": form,
        "groups": groups,
        "current": current,
        "left": len(rows),
        "held": held,
        "dropped_view": dropped,
        "median": services.median_seconds_per_message(Paste.objects.filter(flow=flow.key)),
        "pending": len(rows) - held,
        "failed": failed,
        "kinds": flow.kinds,
        # 목록에서 연 건·주소(`?m=`)로 곧장 연 건은 제목에 초점
        "from_list": not failed
        and (
            request.GET.get("from") == "list"
            or (current is not None and current.card.message.pk == request.GET.get("m"))
        ),
        "last_paste": last,
        "today_pastes": pasted.filter(pasted_at__date=today).count(),
        "today_mails": mailed.count(),
        "today_confirmed": Message.objects.filter(
            paste__flow=flow.key, state=Message.State.CONFIRMED, decided_at__date=today
        ).count(),
        "waiting": Write.objects.filter(
            message__paste__flow=flow.key, status__in=writes.OPEN
        ).count(),
        "notice": notice,
        "ai_working": any(s.working for s in ai_status.values()),
        "reading": _busy(flow.key),
        **flow.page_context(),
    }
    if current:
        # 이 건으로 묶음이 끝난다 — 빠진 건일 수 있는 줄을 봤다고 해야 끝난다
        unseen = next((g.missed for g in groups if g.rows == [current]), [])
        if unseen:
            context |= {"missed": unseen, "missed_seen": flows.digest(unseen)}
        card = current.card
        state = ai_status.get(card.message.pk)
        ai_alerts = [flows.Alert("AI 후보 없음.", state.reason)] if state and state.reason else []
        alerts = flow.alerts(card)
        context |= {
            "card": card,
            "m": card.message,
            "d": card.draft,
            "version": flows.version(card.message),
            "alerts": [a for a in alerts if not a.at_ok]
            + _reading_alerts(card.message)
            + ai_alerts,
            "busy": card.message.reading in Message.BUSY,
            "ok_notes": [a.body for a in alerts if a.at_ok],
            "raw": flow.evidence(card),
            "ok_label": flow.ok_label(card),
            "ok_labels": _ok_labels(flow),
            "kind_tone": flow.kind_tones.get(card.kind, "neutral"),
            "kind_label": flow.kind_label(card),
            **_mail(flow, card.message),
            **flow.card_context(request, card),
        }
    return render(request, "intake/inbox.html", context, status=status)


def page_at(request: HttpRequest, message_id: str, status: int) -> HttpResponse:
    """흐름의 폼이 거절됐다: 확인할 건을 그 건에서 다시 그린다(`request.ax_flow` 가 있어야 한다)."""
    return _page(request, PasteForm(), status=status, at=message_id)


def _ok_labels(flow: flows.Flow) -> str:
    """처리 종류를 고르면 확인 단추 글을 바로 바꾸도록 종류별 글을 넘긴다(ax.js)."""
    if not flow.ok_labels:
        return ""
    return json.dumps({k: flow.ok_labels.get(k, "확인") for k in flow.kinds}, ensure_ascii=False)


def _mail(flow: flows.Flow, message: Message) -> dict[str, object]:
    """메일로 받은 건의 원 메일 머리와 바로 앞 건 링크(고객 재답장)."""
    head = MailHead.objects.filter(paste_id=message.paste_id).first()
    if head is None:
        return {"mail": None}
    previous = later = ""
    if head.previous_id is not None:
        before = Message.objects.filter(paste__mail__pk=head.previous_id).first()
        if before is not None:
            previous = shell.case_url(before)
    after = (
        Message.objects.filter(paste__mail__previous_id=head.pk)
        .select_related("paste")
        .order_by("-paste__mail__received_at")
        .first()
    )
    if after is not None:  # 앞 건으로 따라온 재답장 건으로 돌아가는 길(#193)
        later = shell.case_url(after)
    return {"mail": head, "previous_url": previous, "later_url": later}


@member_page("intake.paste")
def case_page(request: HttpRequest, slug: str, flow: str, message_id: str) -> HttpResponse:
    """확인한 건 읽기 — 고객 문의 원문과 우리가 보낸 답장(있으면). 고치기 없음.
    확인하지 않은 건은 확인할 건의 그 건으로 보낸다(`shell.case_url`)."""
    chosen = _choose(request, flow)
    assert chosen is not None
    message = get_object_or_404(
        Message.objects.select_related("paste"), pk=message_id, paste__flow=chosen.key
    )
    if message.state != Message.State.CONFIRMED:
        return HttpResponseRedirect(shell.case_url(message, chosen))
    card = flows.Card(message, message.draft)
    write = (
        Write.objects.filter(message=message, target=Write.Target.MAIL_REPLY)
        .select_related("reply")
        .first()
    )
    context = shell.context(request, "inbox", "건 보기") | {
        "crumb_section_url": shell.flow_url("inbox", chosen),
        "m": message,
        "no": message.position + 1,
        "name": chosen.title(card),
        "customer_url": flows.customer_url(message.customer_code) if message.customer_code else "",
        "purged": PURGED,
        "write": write,
        "reply": getattr(write, "reply", None) if write else None,
        **_mail(chosen, message),
    }
    return render(request, "intake/case.html", context)


NONE_ENABLED = "켜진 업무가 없습니다"


def _choose(request: HttpRequest, key: str) -> flows.Flow | None:
    """주소의 업무 키로 고른다(없는 키 404). 키 없는 옛 주소는 첫 켜진 업무, 없으면 None."""
    chosen: flows.Flow | None = None
    if key:
        try:
            chosen = flows.find(key)
        except flows.Unknown:
            raise Http404 from None
    else:
        chosen = next(iter(flows.enabled()), None)
    request.ax_flow = chosen  # type: ignore[attr-defined]
    return chosen


def _none_enabled(request: HttpRequest, status: int = 200) -> HttpResponse:
    context = shell.context(request, "inbox") | {"empty": NONE_ENABLED}
    return render(request, "intake/no_flow.html", context, status=status)


@member_page("intake.paste")
def inbox(request: HttpRequest, slug: str, flow: str = "") -> HttpResponse:
    chosen = _choose(request, flow)
    if chosen is None:
        return _none_enabled(request, status=409 if request.method == "POST" else 200)
    if request.method == "GET" and (wanted := request.GET.get("m")):
        done = Message.objects.filter(
            pk=wanted, paste__flow=chosen.key, state=Message.State.CONFIRMED
        ).first()
        if done is not None:  # 확인한 건은 건 읽기로 — 다른 건이 대신 뜨지 않게
            return HttpResponseRedirect(shell.case_url(done, chosen))
    form = PasteForm(request.POST or None)
    if request.method == "POST" and not FlowSettings.current(chosen.key).enabled:
        return _page(request, PasteForm(), status=409, notice="흐름이 꺼져 있습니다.")
    if request.method == "POST" and form.is_valid():
        assert request.user.is_authenticated
        with transaction.atomic():  # 건·AI 일감(없으면 카드 넣기)이 함께 남는다
            paste = services.receive_paste(form.cleaned_data["text"], request.user, chosen)
            ai.queue(paste, current_principal(request))
        unread = chosen.reading_state  # 일감으로 읽는 업무는 아직 몇 건인지 모른다
        said = "붙여넣었습니다." if unread else f"{paste.messages.count()}건으로 나눴습니다."
        shell.notify(request, said, focus=True)
        return HttpResponseRedirect(request.path, status=303)
    return _page(request, form, status=400 if request.method == "POST" else 200)


STEPS = {
    "skip": services.skip,
    "hold": services.hold,
    "restore": services.restore,
    "resend": writes.resend,
    "manual": writes.manual,
    "by_hand": services.by_hand,
}
DONE = {
    "skip": "버렸습니다.",
    "hold": "보류해 넘길 일에 올렸습니다.",
    "restore": "되살렸습니다.",
    "resend": "다시 보냈습니다.",
    "manual": "닫았습니다.",
    "by_hand": "손으로 채웁니다.",
}


ADMIN_SCOPE = "flow.manage"
"""알 수 없는 답장을 24시간 뒤 처리하는 관리자(소유자·관리자 역할)."""
REPLY_QUEUED = "확인해 답장을 보낼 차례에 넣었습니다."
REPLY_DONE = {
    "reply_resend": "답장을 보낼 차례에 다시 넣었습니다.",
    "reply_mark": "직접 보냄으로 표시했습니다.",
}


def _reply_step(request: HttpRequest, message: Message, action: str) -> HttpResponse:
    """쓰기 상태 화면의 답장 단추 — 다시 보내기·주소 고쳐 다시 보내기·직접 보냄(표시)."""
    assert request.user.is_authenticated
    admin = shell.can(request, ADMIN_SCOPE)
    fixing = "to" in request.POST  # 「주소 고쳐 다시 보내기」 칸에서 보냈다
    try:
        if action == "reply_mark":
            write = replies.mark_sent(message.pk, request.user, admin=admin)
        else:
            write = replies.resend(
                message.pk,
                request.user,
                to=request.POST.get("to", ""),
                admin=admin,
                sure=request.POST.get("sure") == "1",
            )
    except replies.Refused as e:
        row = (
            Write.objects.select_related("reply")
            .filter(message=message, target=Write.Target.MAIL_REPLY)
            .first()
        )
        # 칸을 연 채 그 칸의 오류로 — 초점도 그 칸(#193). 그 사이 누가 먼저 처리해 줄에 칸이
        # 없으면 알림으로(#206).
        if fixing and row and "fix" in _reply_acts(row, admin):
            fix = Fix(message.pk, request.POST.get("to", ""), str(e))
            return _writes_page(request, status=409, fix=fix)
        return _writes_page(request, status=409, notice=str(e))
    # 결과는 그 줄 제목(받는 이)의 설명으로 읽힌다(#193).
    shell.notify(request, f"{write.reply.to} {REPLY_DONE[action]}", focus=f"w-{message.pk}")
    return HttpResponseRedirect(shell.flow_url("writes", request.ax_flow), status=303)  # type: ignore[attr-defined]


STALE = "초안이 그 사이 바뀌어 저장하지 않았습니다"
# 이미 정한 건에 온 카드·결정 폼에 하는 말(#392). 열쇠는 `AlreadyDecided` 의 건 상태.
LATE = {
    Message.State.CONFIRMED: "이미 확인한 건이라 고친 값은 들어가지 않았습니다",
    Message.State.SKIPPED: "이미 버린 건이라 고친 값은 들어가지 않았습니다",
    Message.State.HELD: "이미 보류한 건이라 고친 값은 들어가지 않았습니다",
    Message.State.PENDING: "이미 되살린 건입니다",
}


def decided(request: HttpRequest, message: Message, text: str) -> HttpResponse:
    """알리고 그 건을 보여 준다(확인한 건은 건 읽기) — 다른 건으로 넘어가지 않는다."""
    message.refresh_from_db(fields=["state"])
    shell.notify(request, text, focus=True)
    return HttpResponseRedirect(shell.case_url(message), status=303)


def stale(request: HttpRequest, message_id: str) -> HttpResponse:
    """옛 화면의 카드 폼: 저장하지 않았다고 알리고 지금 초안을 다시 그린다(`request.ax_flow`)."""
    shell.notify(request, f"{STALE}.", focus=True)
    inbox = shell.flow_url("inbox", request.ax_flow)  # type: ignore[attr-defined]
    return HttpResponseRedirect(f"{inbox}?m={message_id}", status=303)


@member_page("intake.confirm")
def decide(request: HttpRequest, slug: str, message_id: str) -> HttpResponse:
    message = get_object_or_404(Message.objects.select_related("paste"), pk=message_id)
    request.ax_flow = flows.of(message)  # type: ignore[attr-defined]
    to_writes = request.POST.get("next") == "writes"
    back = shell.flow_url("writes" if to_writes else "inbox", request.ax_flow)  # type: ignore[attr-defined]
    if request.method != "POST":
        return HttpResponseRedirect(back)
    assert request.user.is_authenticated
    action = request.POST.get("action", "confirm")
    if action in REPLY_DONE:
        return _reply_step(request, message, action)
    try:
        if action == "manual" and request.POST.get("sure") != "1":
            notice = "확인 단계를 거치지 않아 닫지 않았습니다."
            return _writes_page(request, status=400, notice=notice)
        if action in ("hold", "skip"):
            step = services.hold if action == "hold" else services.skip
            step(message.pk, request.user, request.POST)
        elif action in STEPS:
            STEPS[action](message.pk, request.user)
        elif action and action != "confirm":
            if not services.rework(message.pk, request.POST, action, current_principal(request)):
                return HttpResponse(status=400)
        else:
            confirming.confirm(message.pk, request.POST, request.user, via="web")
    except services.AlreadyDecided as e:
        # 두 번 누른 둘째면 아래로 내려가 첫 요청과 같은 알림을 낸다(#395).
        if not services.resent(message.pk, action or "confirm", request.POST, request.user):
            return decided(request, message, LATE[e.args[0]])
    except flows.Stale:
        return stale(request, message.pk)
    except (writes.StillWriting, writes.NotOpen, writes.Duplicated, replies.Refused) as e:
        if to_writes:
            return _writes_page(request, status=409, notice=str(e))
        return _page(request, PasteForm(), status=409, notice=str(e))
    except flows.Missing as e:
        card = flows.of(message).failed_card(message, request.POST, e)
        return _page(request, PasteForm(), failed=card, status=400)
    if action and action not in STEPS and action != "confirm":  # 초안만 고쳤다 — 그 건에 머문다
        return HttpResponseRedirect(f"{back}?m={message.pk}", status=303)
    replying = isinstance(request.ax_flow, ConfigFlow) and request.ax_flow.replies  # type: ignore[attr-defined]
    done = DONE.get(action) or (REPLY_QUEUED if replying else "확인했습니다.")
    message.refresh_from_db(fields=["draft", "ai"])  # 확인한 거래처로 알린다
    if action in ("", "confirm") and flows.of(message).write_held(message):
        done = f"{done} 거래처 대기 — 장부에 아직 안 감"
    shell.notify(
        request,
        f"{flows.label_of(message)} {done}",
        undo=message.pk if action == "skip" else "",
        focus=not to_writes,
        link=(
            (flows.of(message).writes_label, shell.flow_url("writes", request.ax_flow))  # type: ignore[attr-defined]
            if replying and action in ("", "confirm")
            else None
        ),
    )
    if action in ("restore", "by_hand"):  # 그 건에 머문다
        return HttpResponseRedirect(f"{back}?m={message.pk}", status=303)
    return HttpResponseRedirect(back, status=303)


@dataclass(frozen=True)
class Fix:
    """거절된 「주소 고쳐 다시 보내기」 — 그 줄의 칸을 연 채 넣은 주소와 칸 오류로 다시 그린다."""

    message_id: str
    to: str
    error: str


@dataclass
class WriteRow:
    write: Write
    state: str
    label: str
    tone: str
    name: str
    summary: str
    reason: str
    acts: frozenset[str] = frozenset()  # 메일 답장 단추(`_reply_acts`)
    sender: str = ""  # 메일 답장의 보낸 계정(판에 적힌 길)
    was: str = ""  # 메일 답장 주소를 고쳤으면 고치기 전 주소(확인한 건의 고객 메일)
    sent_at: datetime | None = None  # 메일 답장이 실제로 나간 때(#196)
    marked: bool = False  # 사람이 「직접 보냄」으로 닫은 줄 — sent_at 은 표시한 때다(#131-43)

    @property
    def cut(self) -> bool:
        """연결을 끊어 못 보낸 답장 — 줄에서 메일 연결로 가는 길을 낸다(#148-17)."""
        reply = self.write.reply if self.write.target == Write.Target.MAIL_REPLY else None
        return (
            reply is not None
            and self.write.status == Write.Status.FAILED
            and (reply.reason == CUT_REASON)
        )

    @property
    def decided(self) -> str:
        """확인한 때 — 오늘이면 시각, 아니면 날짜와 시각."""
        return _when(self.write.message.decided_at)

    @property
    def sent(self) -> str:
        """답장이 나간 때 — 확인한 때와 같은 꼴(#196). 안 나갔으면 빈 값."""
        return _when(self.sent_at) if self.sent_at else ""

    @property
    def sender_label(self) -> str:
        """계정 앞 말 — 나간 줄만 「보낸 계정」, 아직 안 나간 줄은 「보낼 계정」(#170)."""
        return SENDER_LABELS.get(self.state, "보낸 계정")

    @property
    def spot(self) -> str:
        """동작 뒤 초점 자리 이름(`shell.notify(focus=...)`) — 이 줄 제목."""
        return f"w-{self.write.message_id}"

    @property
    def can_act(self) -> bool:
        excel = self.write.target == Write.Target.EXCEL
        return excel and self.state in ("failed", "mismatch", "waiting")


def _when(at: datetime | None) -> str:
    """줄의 때 — 오늘이면 「H:i」, 아니면 「n월 j일 H:i」."""
    if at is None:
        return ""
    local = timezone.localtime(at)
    if local.date() == timezone.localdate(now()):
        return f"{local:%H:%M}"
    return f"{local.month}월 {local.day}일 {local:%H:%M}"


# 쓰기 상태 순서: 손쓸 것부터.
WRITE_STATES = {
    "failed": ("실패", "danger"),
    "mismatch": ("불일치", "mis"),
    "waiting": ("대기", "warning"),
    "writing": ("쓰는 중", "info"),
    "done": ("완료", "success"),
    "changed": ("바뀜", "neutral"),
    "manual": ("닫힘", "neutral"),
}
# 메일 답장 업무의 쓰기 상태 순서(`connector.replies`).
REPLY_STATES = {
    "failed": ("실패", "danger"),
    "bounced": ("반송", "danger"),
    "complained": ("수신 거부", "danger"),
    "unknown": ("알 수 없음", "warning"),
    "waiting": ("대기", "warning"),
    "sending": ("보내는 중", "info"),
    "sent": ("보냄", "success"),
}


# 답장 상태별 계정 앞 말: 나간 줄(보냄·반송·수신 거부)만 「보낸」.
SENDER_LABELS = {
    "waiting": "보낼 계정",
    "sending": "보낼 계정",
    "failed": "보내려던 계정",
    "unknown": "보내려던 계정",
}


CODE_HEAD = {
    Write.Status.BOUNCED: "받는 쪽 메일 서버가 돌려보냈습니다",
    Write.Status.COMPLAINED: "받는 이가 수신을 거부했습니다",
}


def _reply_reason(write: Write) -> str:
    """답장 줄의 작은 글씨 이유 — 받는 이는 줄 제목이라 되풀이하지 않는다(#192). 메일 서비스가
    준 코드 이유(`550 5.1.1 …`)는 사람 말 뒤에 붙인다(#131-37)."""
    reply = write.reply
    if write.status == Write.Status.UNKNOWN:
        if replies.decided(write):
            return "메일 서비스가 보냈는지 알려 주지 않았습니다. 관리자가 처리합니다."
        return "메일 서비스가 보냈는지 알려 주지 않았습니다. 24시간 뒤 관리자가 처리합니다."
    if write.status in (Write.Status.FAILED, Write.Status.BOUNCED, Write.Status.COMPLAINED):
        if not reply.reason:
            return "메일 서비스가 보내지 못했습니다."
        if reply.reason == CUT_REASON:
            return "보내는 곳 메일함 연결이 끊겨 보내지 못했습니다."
        head = CODE_HEAD.get(Write.Status(write.status)) or (
            "메일 서비스가 받지 않았습니다" if reply.rejected else "보내지 못했습니다"
        )
        return f"{head}: {reply.reason}"
    if write.status == Write.Status.WAITING:
        return reply.reason
    return ""


def _reply_acts(write: Write, admin: bool) -> frozenset[str]:
    """답장 줄의 단추: `fix` 주소 고쳐 다시 보내기, `mark` 직접 보냄(표시), `resend` 같은 주소로
    다시 보내기, `sure` 「두 번 갈 수 있습니다」 확인 뒤 다시 보내기."""
    status, reply = write.status, write.reply
    state = replies.state_of(write)
    if replies.needs_fixed_address(state, rejected=reply.rejected, reason=reply.reason):
        return frozenset({"fix", "mark"})  # 반송·수신 거부·서비스가 받지 않은 실패(#194)
    if status == Write.Status.FAILED:
        return frozenset({"resend"})  # 일시 실패·「연결 끊음」
    if status == Write.Status.UNKNOWN and admin and replies.decided(write):
        return frozenset({"mark", "sure"})
    return frozenset()


def _reason(write: Write, held: set[str]) -> str:
    if write.target == Write.Target.MAIL_REPLY:
        return _reply_reason(write)
    return writes.reason(write, held)


def _state(write: Write) -> str:
    busy = (Job.Status.LEASED, Job.Status.WRITING)
    if write.status == Write.Status.WAITING and write.job and write.job.status in busy:
        return "writing"
    return str(write.status)


def _changed(items: list[Write]) -> set[int]:
    """완료한 쓰기 가운데 뒤에 확인한 건이 같은 줄을 다시 쓴 것(바뀐 주문의 옛 줄)."""
    out: set[int] = set()
    for w in items:
        if w.status != Write.Status.DONE or w.message.decided_at is None:
            continue
        mine = set(map(str, w.lines))
        if any(
            o.pk != w.pk
            and o.message.decided_at is not None
            and o.message.decided_at > w.message.decided_at
            and mine & set(map(str, o.lines))
            for o in items
        ):
            out.add(w.pk)
    return out


def _marked(items: Any) -> set[int]:
    """지금 판의 답장을 사람이 「직접 보냄」으로 닫은 쓰기 줄(원장 REPLY_MARKED 의 판)."""
    out: set[int] = set()
    marks = LedgerEntry.objects.filter(
        action=LedgerEntry.Action.REPLY_MARKED, message_id__in=[w.message_id for w in items]
    ).values_list("message_id", "data")
    done = {(mid, (data or {}).get("edition")) for mid, data in marks}
    for w in items:
        if w.status == Write.Status.SENT and (w.message_id, w.reply.edition) in done:
            out.add(w.pk)
    return out


def _closable(flow: flows.Flow) -> tuple[list[Write], list[flows.LooseWrite]]:
    """내려받고 손으로 닫을 수 있는 대기 — (건의 쓰기, 건 없는 일감)."""
    if not flow.exports:
        return [], []
    return writes.waiting(flow.key), _waiting_jobs(flow.loose_writes())


def _line_ids(waiting: list[Write]) -> list[str]:
    return [str(i) for w in waiting for i in w.lines]


def _waiting_jobs(loose: list[flows.LooseWrite]) -> list[flows.LooseWrite]:
    return [x for x in loose if x.state == "waiting"]


@dataclass(frozen=True)
class CloseItem:
    id: str  # 건 id
    label: str


@dataclass(frozen=True)
class Closing:
    """한 번에 「직접 넣음」으로 닫는 확인 칸."""

    writes: list[CloseItem]
    jobs: list[flows.LooseWrite]


def _writes_page(
    request: HttpRequest, status: int = 200, notice: str = "", fix: Fix | None = None
) -> HttpResponse:
    flow = shell.flow_of(request)
    today = timezone.localdate(now())
    replying = isinstance(flow, ConfigFlow) and flow.replies
    admin = shell.can(request, ADMIN_SCOPE)
    states = REPLY_STATES if replying else WRITE_STATES
    still = writes.OPEN + (replies.STILL if replying else ())
    items = (
        Write.objects.filter(Q(status__in=still) | Q(updated_at__date=today))
        .filter(message__paste__flow=flow.key)
        .select_related("message", "job", "reply")
        .order_by("-updated_at")
    )
    order = list(states)
    changed = _changed(list(items))
    handled = _marked(items) if replying else set()
    rows = []
    held = held_sheets()
    for w in items:
        state = "changed" if w.pk in changed else _state(w)
        if state not in states:
            continue
        label, tone = states[state]
        card = flows.Card(w.message, w.message.draft)
        name, acts, sender, was, sent_at = flow.title(card), frozenset[str](), "", "", None
        marked = False
        if replying:
            reply = w.reply
            # 줄 제목은 답장이 실제로 간(가려는) 받는 이 — 원문 보낸 이가 아니다. 보관 기한이 지나
            # 비운 줄은 「지운 답장」(#131-42)
            name = reply.to or "지운 답장"
            acts = _reply_acts(w, admin)
            sender = mail_settings.reply_sender(reply.route, reply.account, reply.connection_id)
            first = flow.reply(w.message)[0] if isinstance(flow, ConfigFlow) else ""
            was = first if first and first.lower() != reply.to.lower() else ""
            sent_at = reply.sent_at
            marked = w.pk in handled
        summary = flow.summary(card)
        rows.append(
            WriteRow(
                w,
                state,
                label,
                tone,
                name,
                summary,
                _reason(w, held),
                acts,
                sender,
                was,
                sent_at,
                marked,
            )
        )
    rows.sort(key=lambda r: order.index(r.state))
    loose = sorted(flow.loose_writes(), key=lambda x: order.index(x.state))
    stats = [
        (label, tone, sum(r.state == k for r in rows) + sum(x.state == k for x in loose))
        for k, (label, tone) in states.items()
    ]
    waiting = writes.waiting(flow.key) if flow.exports else []
    jobs = _waiting_jobs(loose) if flow.exports else []
    closing = None
    if request.GET.get("close"):
        # `job` 이 있으면 그 줄 하나만 — 건 없는 일감 줄의 닫기 단추
        only = request.GET.get("job", "")
        ids = set() if only else {w.pk for w in waiting}
        close_items = [
            CloseItem(r.write.message_id, f"{r.name} · {r.summary}")
            for r in rows
            if r.write.pk in ids
        ]
        picked = [x for x in jobs if not only or x.id == only]
        if close_items or picked:
            closing = Closing(close_items, picked)
    unpriced = flow.unpriced(_line_ids(waiting)) if waiting else 0
    picked_ids = {x.id for x in closing.writes} if closing else set()
    closing_writes = [w for w in waiting if w.message_id in picked_ids]
    context = shell.context(request, "writes") | {
        "unpriced": unpriced,
        "closing_unpriced": flow.unpriced(_line_ids(closing_writes)) if closing_writes else 0,
        "review_url": reverse(flow.review.url, kwargs={"slug": current_tenant().slug})
        if flow.review
        else "",
        "review_label": flow.review.label if flow.review else "",
        "loose": [(x, *states[x.state]) for x in loose],
        "closable_jobs": {x.id for x in jobs},
        "closable": bool(waiting or jobs),
        "closing": closing,
        "rows": rows,
        "stats": stats,
        "ask": fix.message_id if fix else request.GET.get("ask", ""),
        "fix": fix,
        "back": request.GET.get("back", ""),  # 그만두기 뒤 초점이 돌아갈 줄(연 단추)
        "opened": request.GET.get("job", ""),  # 줄에서 연 확인 칸 — 그만두면 그 단추로
        "sheet": "메일 답장" if replying else flow.write_label or flow.write_sheet,
        "notice": notice,
        "writes_tabs": shell.writes_tabs(request, flow),
    }
    return render(request, "intake/writes.html", context, status=status)


@member_page("intake.paste")
def writes_page(request: HttpRequest, slug: str, flow: str = "") -> HttpResponse:
    _choose(request, flow)
    return _writes_page(request)


XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


@member_page("intake.paste")
def writes_export(request: HttpRequest, slug: str, flow: str) -> HttpResponse:
    """쓰기 대기를 엑셀 파일로. 저장하지 않고 상태도 바꾸지 않는다."""
    chosen = _choose(request, flow)
    if chosen is None or not chosen.exports:
        raise Http404
    waiting, loose = _closable(chosen)
    if not waiting and not loose:
        return HttpResponseRedirect(shell.flow_url("writes", chosen), status=303)
    content = chosen.export(_line_ids(waiting))
    response = HttpResponse(content, content_type=XLSX)
    name = f"{chosen.write_label}-{timezone.localdate(now()):%m%d}.xlsx"
    response["Content-Disposition"] = content_disposition_header(True, name)
    response["Cache-Control"] = "no-store"
    return response


@member_page("intake.confirm")
def writes_close(request: HttpRequest, slug: str, flow: str) -> HttpResponse:
    """고른 대기를 한 번에 「직접 넣음」으로."""
    chosen = _choose(request, flow)
    if chosen is None or not chosen.exports:
        raise Http404
    back = shell.flow_url("writes", chosen)
    if request.method != "POST":
        return HttpResponseRedirect(back)
    assert request.user.is_authenticated
    picked, picked_jobs = set(request.POST.getlist("m")), set(request.POST.getlist("j"))
    if request.POST.get("sure") != "1":
        notice = "확인 단계를 거치지 않아 닫지 않았습니다."
        return _writes_page(request, status=400, notice=notice)
    if not picked and not picked_jobs:
        return _writes_page(request, status=400, notice="닫을 건을 고르세요.")
    message_ids = Write.objects.filter(
        message_id__in=picked,
        message__paste__flow=chosen.key,
        target=Write.Target.EXCEL,
        status=Write.Status.WAITING,
    ).values_list("message_id", flat=True)
    loose = [x.id for x in chosen.loose_writes() if x.id in picked_jobs]
    done = writes.close_by_hand(list(message_ids), loose, request.user)
    text = f"{done.closed}건 직접 넣음으로 닫음"
    if done.busy:
        text += f" · {done.busy}건은 도우미가 쓰는 중"
    shell.notify(request, text, focus=True)
    return HttpResponseRedirect(back, status=303)


@member_page("intake.paste")
def handoffs(request: HttpRequest, slug: str) -> HttpResponse:
    if request.method == "POST":
        assert request.user.is_authenticated
        raw = request.POST.get("id", "")
        handoff = get_object_or_404(Handoff, pk=int(raw) if raw.isdigit() else 0)
        who = f"{handoff.to} {handoff.customer}".strip()
        if request.POST.get("action") == "reopen":
            services.reopen_handoff(handoff.pk)
            shell.notify(request, f"{who} 넘겼음 표시를 되돌렸습니다.")
        else:
            services.mark_handoff_done(handoff.pk, request.user)
            shell.notify(request, f"{who} 넘겼음으로 표시했습니다.", reopen=handoff.pk)
        return HttpResponseRedirect(request.path, status=303)
    shown = Handoff.objects.exclude(to=Handoff.ACK).select_related(
        "message", "message__paste", "message__decided_by", "done_by"
    )
    todo = list(shown.filter(done_at=None)[:100])
    done = list(shown.exclude(done_at=None).order_by("-done_at")[:50])
    # 링크(`?h=`)가 가리키는 줄은 한도 밖이어도 그 묶음 끝에 그린다.
    linked = request.GET.get("h", "")
    if linked.isdecimal() and int(linked) not in {h.pk for h in [*todo, *done]}:
        for h in shown.filter(pk=int(linked)):
            (done if h.done_at else todo).append(h)
    items = [_handoff_row(h) for h in [*todo, *done]]
    return render(
        request, "intake/handoffs.html", shell.context(request, "handoffs") | {"items": items}
    )


@dataclass
class HandoffRow:
    h: Handoff
    case: str  # 「n번 이름」
    case_url: str
    case_state: str
    erased: bool = False  # 보관 기한이 지나 건 내용을 지웠다(#131-19)
    by: str = ""  # 올린 사람 — 확인한 사람, 보류 넘길 일은 원장 보류 줄의 사람(#163-6)
    customer_url: str = ""  # 거래처 코드를 아는 줄만

    @property
    def name(self) -> str:
        """거래처 칸 「이름 · 값 · 전화」의 이름 — 거래처 상세 링크는 여기에만 건다."""
        return self.h.customer.split(" · ")[0]

    @property
    def rest(self) -> str:
        return self.h.customer[len(self.name) :]


def _handoff_row(h: Handoff) -> HandoffRow:
    """넘길 일 줄의 건 링크: 확인할 건에 남은 건은 그 건(목록에서 연 건처럼 제목에 초점),
    닫힌 건은 그 업무의 쓰기 상태."""
    m = h.message
    flow = flows.of(m)
    url = shell.case_url(m, flow, from_list=True) if m.state in Message.OPEN else ""
    by = m.decided_by
    if by is None or h.to == Handoff.HELD:
        held = (
            LedgerEntry.objects.filter(message=m, action=LedgerEntry.Action.HELD)
            .select_related("actor")
            .order_by("-at", "-pk")
            .first()
        )
        # 보류 넘길 일의 「올린 사람」은 보류한 사람 — 그 뒤 다른 사람이 정했어도
        if held:
            by = held.actor
    return HandoffRow(
        h,
        flows.label_of(m),
        url or shell.flow_url("writes", flow),
        m.get_state_display(),
        retention.expired(m.paste),
        person(by) if by else "",
        flows.customer_url(h.customer_code) if h.customer_code else "",
    )


@member_page("member.manage")
def report_page(request: HttpRequest, slug: str) -> HttpResponse:
    context = shell.context(request, "report") | {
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
def api_ai(request: HttpRequest, slug: str) -> HttpResponse:
    """확인할 건 폴링: 아직 AI 후보를 묻는 묶음 수와 `?flow=` 업무의 읽는 중인 건."""
    reading = _busy(request.GET.get("flow", ""))
    return JsonResponse({"working": ai.working(), "reading": reading})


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
