"""관리자 「메일 연결」 화면(`flow.manage`): 연결 목록, 연결·다시 연결·받기 권한 더하기·끊기.

연결 상태는 `mailbox_link`(키트 `kit_mailbox` 의 연결 줄 status·reason)에서 온다. 이 모듈은
문구와 연결을 쓰는 업무 설정만 다룬다.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from django.db import transaction
from django.http import Http404, HttpRequest, HttpResponse, HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import current_tenant
from sandcorp_kit.mailbox import conf

from accounts.access import member_page
from intake import mailbox_link, shell
from intake.mailbox_link import Connection, Outcome
from intake.models import FlowDef, FlowSettings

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


def uses(connection_id: str) -> list[str]:
    """그 연결을 쓰는 업무(「견적 문의 (받기·보내기) · 꺼짐」)."""
    names = dict(FlowDef.objects.values_list("key", "name"))
    found = []
    for s in FlowSettings.objects.filter(mailbox_id=connection_id).order_by("flow"):
        parts = [w for w, on in (("받기", s.mail_route == "mailbox"),
                                 ("보내기", s.reply_route == "customer")) if on]  # fmt: skip
        if not parts:
            continue
        found.append(
            f"{names.get(s.flow, s.flow)} ({'·'.join(parts)}){'' if s.enabled else ' · 꺼짐'}"
        )
    return found


@dataclass(frozen=True)
class Card:
    c: Connection
    uses: list[str]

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
        if self.c.state == "connected" or self.c.since is None:
            return 0
        return (now() - self.c.since).days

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
        shell.notify(request, NOT_AVAILABLE)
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
class Released:
    """끊은 연결을 놓은 결과 — 끈 업무 이름, 전달 웹훅·우리 발송으로 되돌린 받는 곳·보내는 곳."""

    off: list[str]
    inlet: bool
    outlet: bool

    def say(self) -> str:
        """끊은 뒤 알림 꼬리 문구(앞에 공백). 아무것도 안 했으면 빈 문자열."""
        parts = [f" {', '.join(self.off)} 업무를 껐습니다."] if self.off else []
        if self.inlet and self.outlet:
            parts.append(" 받는 곳·보내는 곳을 전달 웹훅·우리 발송 주소로 되돌렸습니다.")
        elif self.inlet:
            parts.append(" 받는 곳을 전달 웹훅으로 되돌렸습니다.")
        elif self.outlet:
            parts.append(" 보내는 곳을 우리 발송 주소로 되돌렸습니다.")
        return "".join(parts)


def release(connection_id: str) -> Released:
    """끊은 연결을 쓰던 업무를 끄고, 허용되면 전달 주소·우리 발송으로 되돌린다."""
    defs = {d.key: d for d in FlowDef.objects.all()}
    off: list[str] = []
    inlet = outlet = False
    for s in FlowSettings.objects.filter(mailbox_id=connection_id):
        d = defs.get(s.flow)
        if s.mail_route == "mailbox" and d and "forward" in d.inlets:
            s.mail_route, inlet = "forward", True
        if s.reply_route == "customer" and d and "ours" in d.outlets:
            s.reply_route, outlet = "ours", True
        s.mailbox_id, s.mailbox_folder_id, s.mailbox_folder_name = "", "", ""
        if s.enabled:
            off.append(d.name if d else s.flow)
        s.enabled = False
        s.save()
    return Released(off, inlet, outlet)


def _disconnect(request: HttpRequest) -> HttpResponse:
    c = _chosen(request)
    with transaction.atomic():
        mailbox_link.disconnect(request, c.id)
        done = release(c.id)
    shell.notify(request, f"연결을 끊었습니다: {c.address}.{done.say()}", focus=True)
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
    cards = [Card(c, uses(c.id)) for c in mailbox_link.connections()]
    context = shell.context(request, "mailbox") | {
        "cards": cards,
        "notice": notice(outcome) if outcome else None,
        "providers": [("microsoft", "Outlook 연결"), ("google", "Gmail 연결")],
    }
    return render(request, "intake/mailbox.html", context)
