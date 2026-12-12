"""Slack 연결·채널 목록의 얇은 경계. 화면은 이것만 부른다.

실제 연결(OAuth·설치 줄·채널 목록·끊기)은 `slack.link.KitSlack` 이 kit `kit_slack` 으로 채운다
(앱 ready 가 꽂는다). 시험은 `use()` 로 가짜를 꽂는다.
모든 함수는 지금 테넌트 문맥에서 부른다.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Protocol

from django.http import HttpRequest

type State = Literal["none", "on", "revoked"]


@dataclass(frozen=True)
class Channel:
    id: str
    name: str
    app: bool  # 우리 앱이 그 채널에 들어가 있나(없으면 게시 못 함)


@dataclass(frozen=True)
class Connection:
    state: State
    workspace: str = ""
    domain: str = ""
    by: str = ""
    at: datetime | None = None
    reason: str = ""  # 「다시 연결 필요」의 까닭(앱 지워짐·권한 취소)
    unsent: int = 0  # 「다시 연결 필요」 동안 카드가 안 간 확인 대기 건 수


class ChannelsUnavailable(Exception):
    """채널 목록을 읽지 못했다(Slack 응답 없음·오류)."""


class SlackLink(Protocol):
    def connection(self) -> Connection: ...

    def channels(self, request: HttpRequest) -> list[Channel]:
        """공개 채널 목록. 못 읽으면 `ChannelsUnavailable`."""
        ...

    def start(self, request: HttpRequest) -> str:
        """연결(설치) 허락 화면 주소. 쓸 수 없으면 빈 문자열."""
        ...

    def disconnect(self, request: HttpRequest) -> None:
        """설치를 끊고 토큰을 지운다."""
        ...


class NotConnected:
    def connection(self) -> Connection:
        return Connection("none")

    def channels(self, request: HttpRequest) -> list[Channel]:
        return []

    def start(self, request: HttpRequest) -> str:
        return ""

    def disconnect(self, request: HttpRequest) -> None:
        return None


_link: SlackLink = NotConnected()


def link() -> SlackLink:
    return _link


def use(new: SlackLink) -> SlackLink:
    """경계를 바꿔 끼우고 앞의 것을 돌려준다(#79 의 실제 연결·시험의 가짜)."""
    global _link
    old, _link = _link, new
    return old
