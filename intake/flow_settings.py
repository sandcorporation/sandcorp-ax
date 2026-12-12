"""관리자 「흐름 설정」 화면(`flow.manage`). Slack 칸과 메일 업무마다 메일 칸.

화면은 칸(panel)의 목록이다. 칸마다 문맥을 만드는 함수와 POST 동작(`action`)을 둔다 —
새 칸은 `_panels` 에 문맥을, `ACTIONS` 에 동작을 더한다.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from urllib.parse import urlencode

from django.http import Http404, HttpRequest, HttpResponse, HttpResponseRedirect
from django.shortcuts import render

from accounts.access import member_page
from intake import mail_settings, mailbox_link, mailbox_page, shell, slack_link
from intake.mail_settings import MailPanel
from intake.slack_link import Channel, ChannelsUnavailable, Connection
from mailgate import inbound
from slack.models import SlackChannels

UNREADABLE = "채널 목록을 읽지 못했습니다."
NO_APP_CHANNEL = (
    "앱을 초대한 채널이 없습니다. Slack 채널에서 /invite 로 이 앱을 초대한 뒤 "
    "「채널 목록 다시 읽기」를 누르세요."
)
FOCUS = "slack"  # Slack 칸 동작 뒤 초점: 칸 제목
FOCUS_CHANNELS = "slack-channels"  # 다시 읽기 뒤: 업무 채널 칸(못 고르면 칸 제목)


@dataclass(frozen=True)
class ChannelSlot:
    """흐름 설정의 Slack 채널 자리: 폼 이름·라벨·알리는 것·`SlackChannels` 필드 앞이름."""

    key: str
    label: str
    hint: str
    attr: str

    def saved(self, settings: SlackChannels) -> tuple[str, str]:
        return getattr(settings, f"{self.attr}_id"), getattr(settings, f"{self.attr}_name")

    def keep(self, settings: SlackChannels, channel: Channel | None) -> None:
        setattr(settings, f"{self.attr}_id", channel.id if channel else "")
        setattr(settings, f"{self.attr}_name", channel.name if channel else "")


SLOTS = (
    ChannelSlot("work", "업무 채널", "확인 필요 건 · 엑셀 쓰기 실패·불일치", "work_channel"),
    ChannelSlot("admin", "관리자 채널", "AI 한도 80%·100%", "admin_channel"),
)


@dataclass
class ChannelField:
    slot: ChannelSlot
    chosen: str  # 채널 id, 빈 문자열이면 알리지 않음
    chosen_name: str
    error: str = ""


@dataclass
class SlackPanel:
    conn: Connection
    channels: list[Channel] | None  # None: 못 읽음(또는 연결이 살아 있지 않아 읽지 않음)
    fields: list[ChannelField] = field(default_factory=list)

    @property
    def unreadable(self) -> bool:
        return self.conn.state == "on" and self.channels is None

    @property
    def with_app(self) -> list[Channel]:
        return [c for c in self.channels or [] if c.app]

    @property
    def without_app(self) -> list[Channel]:
        return [c for c in self.channels or [] if not c.app]

    @property
    def no_app_channel(self) -> bool:
        return self.channels is not None and not self.with_app

    @property
    def editable(self) -> bool:
        return self.conn.state == "on" and not self.unreadable and not self.no_app_channel


def _read(request: HttpRequest) -> tuple[Connection, list[Channel] | None]:
    """연결 상태와 채널 목록. 목록을 읽다 토큰 무효가 드러나면 연결 상태를 다시 읽는다."""
    link = slack_link.link()
    conn = link.connection()
    if conn.state != "on":
        return conn, None
    try:
        return conn, link.channels(request)
    except ChannelsUnavailable:
        return link.connection(), None


def slack_panel(
    request: HttpRequest, settings: SlackChannels, draft: Mapping[str, str] | None = None
) -> SlackPanel:
    """Slack 칸 문맥. `draft` 는 저장 못 한 고른 값(폼 이름 → 채널 id)."""
    panel = SlackPanel(*_read(request))
    names = {c.id: c.name for c in panel.channels or []}
    for slot in SLOTS:
        cid, name = slot.saved(settings)
        if draft is not None:
            cid = draft.get(slot.key, "")
            name = names.get(cid, cid)
        panel.fields.append(ChannelField(slot, cid, name))
    return panel


def _channels(request: HttpRequest, settings: SlackChannels) -> HttpResponse:
    draft = {s.key: request.POST.get(s.key, "") for s in SLOTS}
    panel = slack_panel(request, settings, draft)
    if not panel.editable:
        return _page(request, settings, panel, status=400)
    by_id = {c.id: c for c in panel.channels or []}
    for f in panel.fields:
        if not f.chosen:
            continue
        channel = by_id.get(f.chosen)
        if channel is None:
            f.error = "목록에 없는 채널입니다. 채널 목록을 다시 읽으세요."
        elif not channel.app:
            f.error = f"#{channel.name} 채널에 앱이 없습니다. 채널에 앱을 초대하세요."
    if any(f.error for f in panel.fields):
        return _page(request, settings, panel, status=400)
    for f in panel.fields:
        f.slot.keep(settings, by_id.get(f.chosen))
    settings.save()
    shell.notify(request, "채널을 저장했습니다", focus=FOCUS)
    return HttpResponseRedirect(request.path, status=303)


def _reload(request: HttpRequest, settings: SlackChannels) -> HttpResponse:
    try:
        n = sum(c.app for c in slack_link.link().channels(request))
    except ChannelsUnavailable:
        shell.notify(request, UNREADABLE, focus=FOCUS)
    else:
        shell.notify(
            request, f"채널 목록을 다시 읽었습니다. 앱이 있는 채널 {n}개", focus=FOCUS_CHANNELS
        )
    return HttpResponseRedirect(request.path, status=303)


def _connect(request: HttpRequest, settings: SlackChannels) -> HttpResponse:
    url = slack_link.link().start(request)
    if not url:
        shell.notify(request, "Slack 연결을 쓸 수 없습니다.", focus=FOCUS)
        return HttpResponseRedirect(request.path, status=303)
    return HttpResponseRedirect(url, status=303)


def _disconnect(request: HttpRequest, settings: SlackChannels) -> HttpResponse:
    slack_link.link().disconnect(request)
    for slot in SLOTS:
        slot.keep(settings, None)
    settings.save()
    shell.notify(request, "Slack 연결을 끊었습니다. 알림 채널 설정을 비웠습니다.", focus=FOCUS)
    return HttpResponseRedirect(request.path, status=303)


def _mail_invalid(
    request: HttpRequest, settings: SlackChannels, key: str, errors: dict[str, str]
) -> HttpResponse:
    keep = ("inquiry", "staff", "mail_route", "reply_route", "mailbox", "folder", "inquiry_only")
    draft = {k: str(request.POST[k]) for k in keep if k in request.POST}
    mail = mail_settings.panels(key, draft if "inquiry" in request.POST else None)
    for p in mail:
        if p.d.key == key:
            p.errors = errors
    return _page(request, settings, mail=mail, status=400)


def _mail_save(request: HttpRequest, settings: SlackChannels) -> HttpResponse:
    d, mine = mail_settings.mail_flow(request.POST.get("flow", ""))
    inquiry, staff, errors = mail_settings.check_addresses(
        request.POST.get("inquiry", ""), request.POST.get("staff", "")
    )
    if not inquiry and mine.enabled:
        errors.setdefault("inquiry", mail_settings.NEED_INQUIRY)
    mail_route = str(request.POST.get("mail_route", mine.mail_route))
    reply_route = str(request.POST.get("reply_route", mine.reply_route))
    errors |= mail_settings.check_routes(d, mail_route, reply_route)
    mailbox_id = str(request.POST.get("mailbox", mine.mailbox_id))
    found, folder = mail_settings.check_mailbox(
        d.key, mail_route, reply_route, mailbox_id, str(request.POST.get("folder", ""))
    )
    errors |= found
    if errors:
        return _mail_invalid(request, settings, d.key, errors)
    mine.inquiry_address, mine.staff_addresses = inquiry, staff
    mine.mail_route, mine.reply_route = mail_route, reply_route
    if mail_route == "mailbox" or reply_route == "customer":  # 골라 두기만 한 연결은 남기지 않는다
        mine.mailbox_id = mailbox_id
    if folder:
        mine.mailbox_folder_id, mine.mailbox_folder_name = folder.id, folder.name[:255]
        mine.mailbox_inquiry_only = "inquiry_only" in request.POST
    mine.save()
    shell.notify(request, "저장했습니다", focus=mail_settings.focus_of("mail_save", d.key))
    return HttpResponseRedirect(request.path, status=303)


def _mail_switch(request: HttpRequest, settings: SlackChannels) -> HttpResponse:
    d, mine = mail_settings.mail_flow(request.POST.get("flow", ""))
    on = request.POST.get("on") == "1"
    if on and not mine.inquiry_address:
        return _mail_invalid(request, settings, d.key, {"inquiry": mail_settings.NEED_INQUIRY})
    mine.enabled = on
    mine.save()
    text = f"{d.name} {'켰습니다' if on else '껐습니다'}"
    if on and mail_settings.not_forwarded(d.key, mine):  # 켜기는 막지 않고 함께 말한다(#190)
        text += f" · {mail_settings.NOT_FORWARDED}"
    shell.notify(
        request,
        text,
        focus=mail_settings.focus_of("mail_switch", d.key),
    )
    return HttpResponseRedirect(request.path, status=303)


def _mail_reissue(request: HttpRequest, settings: SlackChannels) -> HttpResponse:
    d, _ = mail_settings.mail_flow(request.POST.get("flow", ""))
    new = inbound.reissue(d.key)
    shell.notify(
        request,
        f"새 받는 주소를 발급했습니다. {new.address}",
        focus=mail_settings.focus_of("mail_reissue", d.key),
    )
    return HttpResponseRedirect(request.path, status=303)


def _mailbox_read(request: HttpRequest, settings: SlackChannels) -> HttpResponse:
    """업무 칸의 [받기 권한 더하기]: 고른 Outlook 연결에 받기 범위를 더하러 간다. 폼에서 고른
    받기 경로는 저장하지 않고 돌아올 주소에 실어, 돌아오면 그 경로·폴더 칸이 그대로다(#187)."""
    d, mine = mail_settings.mail_flow(request.POST.get("flow", ""))
    c = mailbox_link.find(str(request.POST.get("mailbox", mine.mailbox_id)))
    if c is None or c.provider != "microsoft":
        raise Http404
    if mine.mailbox_id != c.id:
        mine.mailbox_id = c.id
        mine.save()
    query = {"flow": d.key, "mail_route": request.POST.get("mail_route", "")}
    back = f"{request.path}?{urlencode(query)}"
    url = mailbox_link.start(request, c.provider, back=back, connection_id=c.id, read=True)
    if not url:
        shell.notify(request, mailbox_page.NOT_AVAILABLE)
        return HttpResponseRedirect(request.path, status=303)
    return HttpResponseRedirect(url, status=303)


ACTIONS: dict[str, Callable[[HttpRequest, SlackChannels], HttpResponse]] = {
    "channels": _channels,
    "reload": _reload,
    "connect": _connect,
    "disconnect": _disconnect,
    "mail_save": _mail_save,
    "mail_switch": _mail_switch,
    "mail_reissue": _mail_reissue,
    "mailbox_read": _mailbox_read,
}


def _page(
    request: HttpRequest,
    settings: SlackChannels,
    slack: SlackPanel | None = None,
    status: int = 200,
    *,
    mail: list[MailPanel] | None = None,
) -> HttpResponse:
    context = shell.context(request, "flow_settings") | {
        "mail": mail if mail is not None else mail_settings.panels(),
        "slack": slack or slack_panel(request, settings),
        "unreadable": UNREADABLE,
        "no_app_channel": NO_APP_CHANNEL,
    }
    return render(request, "intake/flow_settings.html", context, status=status)


@member_page("flow.manage")
def flow_settings(request: HttpRequest, slug: str) -> HttpResponse:
    settings = SlackChannels.current()
    if request.method == "POST":
        action = ACTIONS.get(request.POST.get("action", ""))
        if action is None:
            raise Http404
        return action(request, settings)
    return _page(request, settings, mail=_returned(request))


def _returned(request: HttpRequest) -> list[MailPanel] | None:
    """공급자에서 돌아왔으면 그 업무 칸에 결과를 싣는다(받기 권한 뒤엔 폴더 칸에 초점). 떠날 때
    고른 받기 경로(`mail_route`, 허용된 길만)를 되살린다 — 아니면 폴더 칸이 숨어 초점이 못 간다."""
    outcome = mailbox_link.outcome(request)
    if outcome is None:
        return None
    mail = mail_settings.panels()
    key = request.GET.get("flow", "")
    for p in mail:
        if p.d.key == key:
            p.notice = mailbox_page.notice(outcome)
            route = request.GET.get("mail_route", "")
            if route in {c.value for c in p.inlets}:
                p.mail_route = route
            p.focus_folder = outcome.done == "read_added"
    return mail
