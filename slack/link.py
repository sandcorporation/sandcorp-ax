"""흐름 설정 화면의 Slack 경계(`intake.slack_link.SlackLink`)를 키트 `kit_slack` 으로 채운다.

설치 줄·토큰·OAuth state 는 키트 것이다. 여기는 그 상태를 화면 말로 옮기고, 승인 화면에서
돌아올 테넌트 주소 이름들을 세션에 적어 둔다(`slack.views.back`).
"""

from __future__ import annotations

from collections.abc import Mapping
from contextlib import suppress

from django.contrib.auth import get_user_model
from django.http import HttpRequest
from sandcorp_kit.core.context import current_tenant
from sandcorp_kit.core.errors import KitError, NotFound
from sandcorp_kit.perm.check import current_principal
from sandcorp_kit.slack import install, posting, service
from sandcorp_kit.slack.models import SlackInstallation

from intake.slack_cases import person
from intake.slack_link import Channel, ChannelsUnavailable, Connection, Saved, State
from slack import cards
from slack.models import SlackChannels

BACK_KEY = "ax.slack.back"
_STATES: dict[str, State] = {
    SlackInstallation.Status.CONNECTED: "on",
    SlackInstallation.Status.NEEDS_RECONNECT: "revoked",
}


REASONS = {
    "app_uninstalled": "Slack 워크스페이스에서 앱이 지워졌습니다.",
    "tokens_revoked": "Slack에서 앱 권한이 취소됐습니다.",
    "invalid_auth": "Slack이 앱의 인증을 거절했습니다(앱이 지워졌거나 권한이 취소됨).",
}


def started_slugs(request: HttpRequest) -> list[str]:
    """돌아올 곳으로 적어 둔 업무 공간 — 옛 세션 값이 글 하나여도 목록으로 읽는다."""
    raw = request.session.get(BACK_KEY, [])
    return [str(x) for x in ([raw] if isinstance(raw, str) else raw)]


class ChannelRows:
    """`intake.slack_link.ChannelStore` — 문맥 테넌트의 `SlackChannels` 줄."""

    def saved(self) -> Saved:
        row = SlackChannels.current()
        return {
            "work_channel": (row.work_channel_id, row.work_channel_name),
            "admin_channel": (row.admin_channel_id, row.admin_channel_name),
        }

    def save(self, chosen: Mapping[str, Channel | None]) -> None:
        row = SlackChannels.current()
        for slot, channel in chosen.items():
            setattr(row, f"{slot}_id", channel.id if channel else "")
            setattr(row, f"{slot}_name", channel.name if channel else "")
        row.save()


class KitSlack:
    def connection(self) -> Connection:
        row = SlackInstallation.objects.filter(live_tenant_id=current_tenant().pk).first()
        if row is None:
            return Connection("none")
        by = SlackChannels.current().connected_by_id
        user = get_user_model().objects.filter(pk=by).first() if by else None
        state = _STATES.get(row.status, "none")
        return Connection(
            state,
            workspace=row.team_name or row.team_id,  # 이름이 없던 옛 줄은 team id
            by=person(user) if user else "",
            at=row.installed_at,
            reason=REASONS.get(row.reconnect_reason, "") if state == "revoked" else "",
            unsent=cards.unsent() if state == "revoked" else 0,
        )

    def channels(self, request: HttpRequest) -> list[Channel]:
        try:
            found = posting.refresh_channels(current_principal(request))
        except KitError as error:  # 일시 오류·토큰 무효(키트가 설치를 멈춘다)·연결 없음
            raise ChannelsUnavailable from error
        return [Channel(c.id, c.name, app=True) for c in found]  # 봇이 든 채널만 온다

    def start(self, request: HttpRequest) -> str:
        try:
            url = install.start(current_principal(request))
        except KitError:
            return ""
        # 탭마다 시작할 수 있다 — 돌아올 때 어느 쪽인지는 설치 줄이 말한다(slack.views.back).
        slug = current_tenant().slug
        started = [x for x in started_slugs(request) if x != slug]
        request.session[BACK_KEY] = [*started, slug]
        return url

    def disconnect(self, request: HttpRequest) -> None:
        with suppress(NotFound):  # 이미 끊겼다
            service.disconnect(current_principal(request))
