"""관리자 「흐름 설정」 화면(`flow.manage`). 지금은 Slack 칸 하나.

화면은 칸(panel)의 목록이다. 칸마다 문맥을 만드는 함수와 POST 동작(`action`)을 둔다 —
새 칸은 `_panels` 에 문맥을, `ACTIONS` 에 동작을 더한다.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field

from django.http import Http404, HttpRequest, HttpResponse, HttpResponseRedirect
from django.shortcuts import render

from accounts.access import member_page
from intake import shell, slack_link
from intake.slack_link import Channel, ChannelsUnavailable, Connection
from slack.models import SlackChannels

UNREADABLE = "채널 목록을 읽지 못했습니다."
NO_APP_CHANNEL = "앱을 초대한 채널이 없습니다."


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
    ChannelSlot("work", "업무 채널", "확인 필요 건 · 엑셀 쓰기 실패", "work_channel"),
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
    shell.notify(request, "채널을 저장했습니다")
    return HttpResponseRedirect(request.path, status=303)


def _reload(request: HttpRequest, settings: SlackChannels) -> HttpResponse:
    try:
        n = sum(c.app for c in slack_link.link().channels(request))
    except ChannelsUnavailable:
        shell.notify(request, UNREADABLE)
    else:
        shell.notify(request, f"채널 목록을 다시 읽었습니다. 앱이 있는 채널 {n}개")
    return HttpResponseRedirect(request.path, status=303)


def _connect(request: HttpRequest, settings: SlackChannels) -> HttpResponse:
    url = slack_link.link().start(request)
    if not url:
        shell.notify(request, "Slack 연결을 쓸 수 없습니다.")
        return HttpResponseRedirect(request.path, status=303)
    return HttpResponseRedirect(url, status=303)


def _disconnect(request: HttpRequest, settings: SlackChannels) -> HttpResponse:
    slack_link.link().disconnect(request)
    for slot in SLOTS:
        slot.keep(settings, None)
    settings.save()
    shell.notify(request, "Slack 연결을 끊었습니다. 알림 채널 설정을 비웠습니다.")
    return HttpResponseRedirect(request.path, status=303)


ACTIONS: dict[str, Callable[[HttpRequest, SlackChannels], HttpResponse]] = {
    "channels": _channels,
    "reload": _reload,
    "connect": _connect,
    "disconnect": _disconnect,
}


def _page(
    request: HttpRequest,
    settings: SlackChannels,
    slack: SlackPanel | None = None,
    status: int = 200,
) -> HttpResponse:
    context = shell.context(request, "flow_settings") | {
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
    return _page(request, settings)
