"""메일 서비스 경계 — 인바운드 해석·서명 검증·보내기·`Message-ID` 조회·반송 이벤트 해석.

메일 서비스는 아직 정하지 않았다. 앱은 이 인터페이스만 쓰고, 어떤 구현을 쓸지는 키트 Slot
`mailgate.service`(설정 `MAIL_SERVICE`)가 정한다. 지금 구현은 가짜(`mailgate.fake`) 하나다.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal, Protocol

type EventKind = Literal["inbound", "delivery"]
type Lookup = Literal["sent", "failed", "unknown"]


class BadSignature(Exception):
    """서명이 없거나 틀렸다(웹훅 401)."""


class BadPayload(Exception):
    """서명은 맞는데 본문을 해석하지 못했다(웹훅 400)."""


class SendRejected(Exception):
    """서비스가 받지 않았다 — 다시 보내도 같다(주소·내용 문제)."""


class SendUnavailable(Exception):
    """서비스에 닿지 못했다 — 나중에 다시 보낼 수 있다."""


@dataclass(frozen=True, slots=True)
class Signed:
    """서명이 확인된 웹훅 한 건의 머리 — 이벤트 id·서비스가 서명한 시각·종류."""

    event_id: str
    at: datetime
    kind: EventKind


@dataclass(frozen=True, slots=True)
class InboundMail:
    """받은 메일 한 통. `spam`·`spf`·`dkim` 은 서비스 판정이다."""

    message_id: str
    sender: str
    sender_name: str
    to: tuple[str, ...]
    subject: str
    date: datetime | None
    text: str
    html: str = ""
    headers: tuple[tuple[str, str], ...] = ()
    spam: bool = False
    spf: bool = False
    dkim: bool = False
    envelope_from: str = ""

    def header(self, name: str) -> str:
        """머리 하나(대소문자 무시, 여럿이면 첫 값). 없으면 빈 문자열."""
        wanted = name.lower()
        return next((v for k, v in self.headers if k.lower() == wanted), "")


@dataclass(frozen=True, slots=True)
class DeliveryEvent:
    """보낸 메일의 반송(`bounce`)·수신 거부(`complaint`). `permanent` 는 hard 반송."""

    kind: Literal["bounce", "complaint"]
    message_id: str
    address: str
    reason: str = ""
    permanent: bool = True


@dataclass(frozen=True, slots=True)
class OutgoingMail:
    """보낼 메일. `message_id` 를 주면 그 값으로, 비우면 서비스 구현이 만든다."""

    from_name: str
    from_addr: str
    to: str
    subject: str
    text: str
    reply_to: str = ""
    headers: Mapping[str, str] = field(default_factory=dict)
    message_id: str = ""


class MailService(Protocol):
    def verify(self, headers: Mapping[str, str], body: bytes) -> Signed:
        """원본 바이트로 서명을 확인한다. 틀리면 `BadSignature`."""
        ...

    def parse_inbound(self, body: bytes) -> InboundMail:
        """서명을 확인한 인바운드 본문 → 메일. 해석 못 하면 `BadPayload`."""
        ...

    def parse_delivery(self, body: bytes) -> list[DeliveryEvent]:
        """서명을 확인한 반송·수신 거부 본문 → 이벤트들. 해석 못 하면 `BadPayload`."""
        ...

    def send(self, mail: OutgoingMail) -> str:
        """보내고 그 메일의 `Message-ID` 를 돌려준다. `SendRejected`·`SendUnavailable`."""
        ...

    def lookup(self, message_id: str) -> Lookup:
        """우리가 보낸 `Message-ID` 의 결과 — 보냄·실패·모름."""
        ...


def service() -> MailService:
    """설정이 고른 메일 서비스. 고르지 않았거나 가짜를 막은 환경이면 키트 설정 오류."""
    from mailgate.slots import mail_service

    return mail_service.resolve()
