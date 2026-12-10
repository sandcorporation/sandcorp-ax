"""흐름 설정 화면의 Slack 경계(`intake.slack_link.SlackLink`)를 키트 `kit_slack` 으로 채운다.

설치 줄·토큰·OAuth state 는 키트 것이다. 여기는 그 상태를 화면 말로 옮기고, 승인 화면에서
돌아올 테넌트 주소 이름을 세션에 적어 둔다(`slack.views.back`).
"""

from __future__ import annotations

from contextlib import suppress

from django.contrib.auth import get_user_model
from django.http import HttpRequest
from sandcorp_kit.core.context import current_tenant
from sandcorp_kit.core.errors import KitError, NotFound
from sandcorp_kit.perm.check import current_principal
from sandcorp_kit.slack import install, posting, service
from sandcorp_kit.slack.models import SlackInstallation

from intake.slack_link import Channel, ChannelsUnavailable, Connection, State
from slack.models import SlackChannels

BACK_KEY = "ax.slack.back"
_STATES: dict[str, State] = {
    SlackInstallation.Status.CONNECTED: "on",
    SlackInstallation.Status.NEEDS_RECONNECT: "revoked",
}


def person(user: object) -> str:
    full = user.get_full_name() if hasattr(user, "get_full_name") else ""
    return str(full or (getattr(user, "email", "") or "").split("@")[0])


class KitSlack:
    def connection(self) -> Connection:
        row = SlackInstallation.objects.filter(live_tenant_id=current_tenant().pk).first()
        if row is None:
            return Connection("none")
        by = SlackChannels.current().connected_by_id
        user = get_user_model().objects.filter(pk=by).first() if by else None
        return Connection(
            _STATES.get(row.status, "none"),
            workspace=row.team_id,
            by=person(user) if user else "",
            at=row.installed_at,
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
        request.session[BACK_KEY] = current_tenant().slug
        return url

    def disconnect(self, request: HttpRequest) -> None:
        with suppress(NotFound):  # 이미 끊겼다
            service.disconnect(current_principal(request))
