"""시험용 가짜 Slack 경계(`slack_link.use(FakeSlack())`)."""

from __future__ import annotations

from datetime import UTC, datetime

from django.http import HttpRequest

from intake import slack_link
from intake.slack_link import Channel, ChannelsUnavailable, Connection

CHANNELS = [
    Channel("C1", "주문-접수", app=True),
    Channel("C2", "ax-관리", app=True),
    Channel("C3", "물류", app=False),
]


class FakeSlack:
    def __init__(self) -> None:
        self.state: slack_link.State = "on"
        self.list: list[Channel] | None = list(CHANNELS)  # None: 못 읽음
        self.disconnected = False

    def connection(self) -> Connection:
        if self.state == "none":
            return Connection("none")
        at = datetime(2026, 12, 3, 5, 20, tzinfo=UTC)
        return Connection(self.state, "한빛상사", "hanbit-co", "정하윤", at)

    def channels(self, request: HttpRequest) -> list[Channel]:
        if self.list is None:
            raise ChannelsUnavailable
        return self.list

    def start(self, request: HttpRequest) -> str:
        return "https://slack.example.test/oauth?state=s"

    def disconnect(self, request: HttpRequest) -> None:
        self.disconnected = True
        self.state = "none"
