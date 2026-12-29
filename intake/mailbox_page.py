"""관리자 「메일 연결」 화면(`flow.manage`): 연결 목록, 연결·다시 연결·받기 권한 더하기·끊기.

연결 상태는 `mailbox_link`(키트 `kit_mailbox` 의 연결 줄 status·reason)에서 온다. 이 모듈은
문구와 연결을 쓰는 업무 설정만 다룬다.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime

from django.db import transaction
from django.db.models import Count
from django.http import Http404, HttpRequest, HttpResponse, HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import current_tenant
from sandcorp_kit.mailbox import conf

from accounts import korean
from accounts.access import member_page
from accounts.notices import notify
from intake import mailbox_link, replies, shell
from intake.mailbox_link import Connection, Outcome
from intake.models import FlowDef, FlowSettings
from mailgate.service import INLET_LABELS, OUTLET_LABELS

# needs_reconnect 이유(키트 오류 가름의 `reason` → 화면 말).
REASONS = {
    "invalid_grant": "메일 계정에서 권한을 거뒀거나 비밀번호가 바뀌었습니다",
    "consent_required": "회사 관리자가 동의를 거뒀습니다",
    "AADSTS65001": "회사 관리자가 동의를 거뒀습니다",
    "scope_missing": "허락한 권한이 모자랍니다",
    "forbidden": "메일 계정이 이 앱의 권한을 받지 않습니다",
    "domain_policy": "회사 관리자가 이 앱을 막았습니다",
    "unauthorized": "공급자가 연결을 받지 않습니다",
}

# 실패 이유 → (제목, 말).
FAILURES: dict[str, tuple[str, str]] = {
    "cancelled": ("연결을 취소했습니다", "공급자 화면에서 취소했습니다. 다시 시도할 수 있습니다."),
    "state_mismatch": (
        "연결하지 않았습니다",
        "돌아온 요청이 보낸 요청과 맞지 않거나(state 불일치) 그 사이 연결을 끊었습니다. "
        "이 화면에서 다시 시작하세요.",
    ),
    "scope_missing": ("권한이 모자랍니다", "허락 화면에서 요청한 권한을 모두 허락해야 합니다."),
    "account_taken": ("이 계정은 연결할 수 없습니다", "다른 회사에 이미 연결된 계정입니다."),
    "provider_error": ("공급자가 응답하지 않았습니다", "잠시 뒤 다시 시도하세요."),
    "admin_consent_required": (
        "회사 관리자 승인이 필요합니다",
        "Microsoft 365 관리자가 아래 주소에서 승인하면 연결할 수 있습니다.",
    ),
    "already_connected": ("이미 연결된 계정입니다", "목록에 있는 연결을 쓰세요."),
    "mailbox_not_configured": (
        "메일함 연결이 설정되지 않았습니다",
        "이 공급자의 연결 설정이 없어 연결할 수 없습니다.",
    ),
    "account_mismatch": (
        "처음 연결한 계정으로만 다시 연결할 수 있습니다",
        "다른 계정은 새로 연결하세요.",
    ),
}

NOT_AVAILABLE = "메일 연결을 쓸 수 없습니다."


@dataclass(frozen=True)
class Notice:
    tone: str  # success·error
    title: str
    text: str = ""
    consent_url: str = ""


def notice(outcome: Outcome) -> Notice:
    """공급자에서 돌아온 결과의 알림."""
    if outcome.done == "failed":
        title, text = FAILURES.get(outcome.failure or "", FAILURES["provider_error"])
        return Notice("error", title, text, outcome.consent_url)
    if outcome.done == "read_added":
        return Notice("success", f"받기 권한을 더했습니다: {outcome.address}")
    if outcome.done == "reconnected":
        return Notice("success", f"다시 연결됨: {outcome.address}")
    return Notice("success", f"연결됨: {outcome.address}")


def reason(c: Connection) -> str:
    return REASONS.get(c.reason, c.reason or "공급자가 연결을 받지 않습니다")


@dataclass(frozen=True)
class Link:
    """대기 답장이 있는 업무 하나 — 이름·그 업무의 대기 수·그 업무 답장 상태 화면."""

    name: str
    count: int
    url: str


@dataclass(frozen=True)
class Waiting:
    """그 연결로 나갈 대기 답장 수와 업무마다의 답장 상태 화면(`links`, 권한 없으면 빔)."""

    count: int = 0
    links: tuple[Link, ...] = ()

    @property
    def url(self) -> str:
        """대기 답장이 한 업무에만 있을 때 그 화면(여럿이면 빈 글 — `links` 로 업무마다)."""
        return self.links[0].url if len(self.links) == 1 else ""


def waiting(connection_id: str, *, can_see: bool = True) -> Waiting:
    """대기 답장(`replies.waiting` — 끊기·다시 연결과 같은 줄)의 수. 볼 수 있는 사람에게는 대기가
    있는 업무마다 그 업무의 답장 상태 화면 링크(#148-42)."""
    rows = replies.waiting(connection_id)
    count = rows.count()
    if not (count and can_see):
        return Waiting(count)
    per = (
        rows.order_by()
        .values_list("write__message__paste__flow")
        .annotate(n=Count("pk"))
        .order_by("write__message__paste__flow")
    )
    names = dict(FlowDef.objects.values_list("key", "name"))
    slug = current_tenant().slug
    return Waiting(
        count,
        tuple(
            Link(
                names.get(flow, flow),
                n,
                reverse("intake:flow_writes", kwargs={"slug": slug, "flow": flow}),
            )
            for flow, n in per
            if flow
        ),
    )


@dataclass(frozen=True)
class Use:
    """연결을 쓰는 업무 하나 — 「견적 문의 (받기·보내기) · 꺼짐」과 그 업무의 흐름 설정 자리."""

    text: str
    url: str


def uses(connection_id: str) -> list[Use]:
    """그 연결을 쓰는 업무. 이 화면을 보면(`flow.manage`) 흐름 설정도 열 수 있다(#148-24)."""
    names = dict(FlowDef.objects.values_list("key", "name"))
    base = reverse("intake:flow_settings", kwargs={"slug": current_tenant().slug})
    found = []
    for s in FlowSettings.using_mailbox([connection_id]).order_by("flow"):
        parts = [w for w, on in (("받기", s.mail_route == "mailbox"),
                                 ("보내기", s.reply_route == "customer")) if on]  # fmt: skip
        text = f"{names.get(s.flow, s.flow)} ({'·'.join(parts)}){'' if s.enabled else ' · 꺼짐'}"
        found.append(Use(text, f"{base}#ml-{s.flow}-h"))
    return found


@dataclass(frozen=True)
class Card:
    c: Connection
    uses: list[Use]
    effects: list[Effect] = field(default_factory=list)  # 끊으면 생길 일(`plan`)
    waiting: Waiting = field(default_factory=Waiting)

    @property
    def cut_lines(self) -> list[str]:
        """끊기 확인 창 — 꺼질 업무·새 문의 멈춤·받는 곳·보내는 곳이 어디로 돌아가는지."""
        return tell(self.effects, done=False)

    @property
    def reason(self) -> str:
        return reason(self.c)

    @property
    def send_only(self) -> bool:
        """보내기만 허락받은 Outlook 연결 — 받기는 [받기 권한 더하기]로 동의를 한 번 더 지난다."""
        c = self.c
        return c.provider == "microsoft" and not c.can_read and c.state == "connected"

    @property
    def refill_days(self) -> int:
        """시작점이 만료됐을 때 거꾸로 메우는 날 수(키트 `GAP_DAYS`)."""
        return conf.gap_days()

    @property
    def down_days(self) -> int:
        """끊긴 지 며칠 — 「…부터」와 같은 값(`since`)에서 잰다. 끊기지 않았으면 0."""
        if self.c.state == "connected":
            return 0
        return mailbox_link.days_down(self.c.since, now())

    @property
    def refill_short(self) -> bool:
        """지금 다시 연결해도 끊긴 동안 메일을 다 받지 못할 수 있나."""
        return self.down_days >= self.refill_days

    @property
    def gap_shown(self) -> bool:
        """다시 받으며 일부만 메웠다는 경고 — 연결된 뒤(받기를 다시 시작한 뒤)의 일이다."""
        return self.c.state == "connected" and self.c.gap_days > self.refill_days

    @property
    def gap_until(self) -> datetime | None:
        """그 경고가 사라지는 때."""
        return self.c.gap_at + mailbox_link.GAP_SHOWN if self.c.gap_at else None


def _start(request: HttpRequest, url: str) -> HttpResponse:
    if not url:
        notify(request, NOT_AVAILABLE)
        return HttpResponseRedirect(request.path, status=303)
    return HttpResponseRedirect(url, status=303)


def _chosen(request: HttpRequest) -> Connection:
    c = mailbox_link.find(request.POST.get("id", ""))
    if c is None:
        raise Http404
    return c


def _connect(request: HttpRequest) -> HttpResponse:
    p = request.POST.get("provider", "")
    if p not in mailbox_link.PROVIDER_LABELS:
        raise Http404
    return _start(request, mailbox_link.start(request, p, back=request.path))


def _reconnect(request: HttpRequest) -> HttpResponse:
    c = _chosen(request)
    url = mailbox_link.start(request, c.provider, back=request.path, connection_id=c.id)
    return _start(request, url)


def _read(request: HttpRequest) -> HttpResponse:
    c = _chosen(request)
    if c.provider != "microsoft":
        raise Http404
    url = mailbox_link.start(request, c.provider, back=request.path, connection_id=c.id, read=True)
    return _start(request, url)


@dataclass(frozen=True)
class Effect:
    """연결을 끊으면 그 연결을 쓰는 업무 하나에 생기는 일. 받는 곳·보내는 곳은 그 연결을 썼을
    때만 — 돌아갈 길의 이름(업무 정의가 허용하면 자동 전달·서비스 발송 주소), 없으면 `NOWHERE`."""

    name: str
    on: bool  # 켜져 있어 끈다
    inlet: str | None = None
    outlet: str | None = None


NOWHERE = ""


def _route(place: str, to: str | None, done: bool) -> str:
    if to is None:
        return ""
    if to == NOWHERE:
        return f"{place}을 되돌릴 길이 없어 흐름 설정에서 다시 골라야 합니다."
    say = f"「{to}」{korean.ro(to)}"
    return f"{place}을 {say} 되돌렸습니다." if done else f"{place}은 {say} 돌아갑니다."


def tell(effects: list[Effect], *, done: bool) -> list[str]:
    """끊기 확인 창(`done` 거짓)과 끊은 뒤 알림(참)의 문장 — 같은 계획에서 나온다(#171)."""
    lines = []
    for e in effects:
        words = []
        if e.on:
            words.append(f"{e.name} 업무를 {'껐습니다' if done else '끕니다'}.")
            words.append("다시 켤 때까지 새 문의를 받지 않습니다.")
        words += [_route("받는 곳", e.inlet, done), _route("보내는 곳", e.outlet, done)]
        words = [w for w in words if w]
        if words and not e.on:
            words[0] = f"{e.name}: {words[0]}"
        lines.append(" ".join(words))
    return [w for w in lines if w]


def plan(connection_id: str) -> list[Effect]:
    """그 연결을 끊으면 업무마다 생길 일(아직 바꾸지 않는다)."""
    defs = {d.key: d for d in FlowDef.objects.all()}
    effects = []
    for s in FlowSettings.using_mailbox([connection_id]).order_by("flow"):
        d = defs.get(s.flow)
        inlet = outlet = None
        if s.mail_route == "mailbox":
            inlet = INLET_LABELS["forward"] if d and "forward" in d.inlets else NOWHERE
        if s.reply_route == "customer":
            outlet = OUTLET_LABELS["ours"] if d and "ours" in d.outlets else NOWHERE
        effects.append(Effect(d.name if d else s.flow, s.enabled, inlet, outlet))
    return effects


def release(connection_id: str) -> list[Effect]:
    """끊은 연결을 쓰던 업무를 끄고, 허용되면 전달 주소·우리 발송으로 되돌린다(`plan` 그대로).
    연결 id·폴더는 쓰지 않던 업무에 남은 것까지 비운다 — 그 업무의 켜기는 그대로."""
    effects = plan(connection_id)
    for s in FlowSettings.using_mailbox([connection_id]):
        d = FlowDef.objects.filter(key=s.flow).first()
        if s.mail_route == "mailbox" and d and "forward" in d.inlets:
            s.mail_route = "forward"
        if s.reply_route == "customer" and d and "ours" in d.outlets:
            s.reply_route = "ours"
        s.enabled = False
        s.save()
    FlowSettings.objects.filter(mailbox_id=connection_id).update(
        mailbox_id="", mailbox_folder_id="", mailbox_folder_name=""
    )
    return effects


def _disconnect(request: HttpRequest) -> HttpResponse:
    c = _chosen(request)
    with transaction.atomic():
        mailbox_link.disconnect(request, c.id)
        done = release(c.id)
    said = " ".join([f"연결을 끊었습니다: {c.address}.", *tell(done, done=True)])
    notify(request, said, focus=True)
    return HttpResponseRedirect(request.path, status=303)


ACTIONS: dict[str, Callable[[HttpRequest], HttpResponse]] = {
    "connect": _connect,
    "reconnect": _reconnect,
    "read": _read,
    "disconnect": _disconnect,
}


def url() -> str:
    return reverse("intake:mailbox", kwargs={"slug": current_tenant().slug})


@member_page("flow.manage")
def mailbox_page(request: HttpRequest, slug: str) -> HttpResponse:
    if request.method == "POST":
        action = ACTIONS.get(request.POST.get("action", ""))
        if action is None:
            raise Http404
        return action(request)
    outcome = mailbox_link.outcome(request)
    see = shell.can(request, "intake.paste")  # 답장 상태 화면을 볼 권한
    cards = [
        Card(c, uses(c.id), plan(c.id), waiting(c.id, can_see=see))
        for c in mailbox_link.connections()
    ]
    ready = mailbox_link.configured()
    context = shell.context(request, "mailbox") | {
        "cards": cards,
        "notice": notice(outcome) if outcome else None,
        "providers": [
            (p, label)
            for p, label in (("microsoft", "Outlook 연결"), ("google", "Gmail 연결"))
            if p in ready
        ],
        "ready": ready,
    }
    return render(request, "intake/mailbox.html", context)
