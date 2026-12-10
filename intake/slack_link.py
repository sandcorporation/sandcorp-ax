"""Slack 연결·채널 목록의 얇은 경계. 화면은 이것만 부른다.

실제 연결(OAuth·설치 줄·`conversations.list`·`auth.revoke`)은 kit `slack` 판이 채운다(#79).
그 전에는 `NotConnected` — 늘 미연결. 시험은 `use()` 로 가짜를 꽂는다.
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


class ChannelsUnavailable(Exception):
    """채널 목록을 읽지 못했다(Slack 응답 없음·오류)."""


class SlackLink(Protocol):
    def connection(self) -> Connection: ...

    def channels(self) -> list[Channel]:
        """공개 채널 목록. 못 읽으면 `ChannelsUnavailable`."""
        ...

    def start(self, request: HttpRequest) -> str:
        """연결(설치) 허락 화면 주소. 쓸 수 없으면 빈 문자열."""
        ...

    def disconnect(self) -> None:
        """토큰을 무르고(`auth.revoke`) 설치 줄을 지운다."""
        ...


class NotConnected:
    def connection(self) -> Connection:
        return Connection("none")

    def channels(self) -> list[Channel]:
        return []

    def start(self, request: HttpRequest) -> str:
        return ""

    def disconnect(self) -> None:
        return None


_link: SlackLink = NotConnected()


def link() -> SlackLink:
    return _link


def use(new: SlackLink) -> SlackLink:
    """경계를 바꿔 끼우고 앞의 것을 돌려준다(#79 의 실제 연결·시험의 가짜)."""
    global _link
    old, _link = _link, new
    return old
