"""메일 서비스 경계 — 인바운드 해석·서명 검증·보내기·`Message-ID` 조회·반송 이벤트 해석.

받는 길(`InletKind`)과 보내는 길(`OutletKind`)이 둘씩이다. 받기: 자동 전달(`forward`)·연결된
메일함(`mailbox`, OAuth). 보내기: 서비스 발송 주소(`ours`)·연결한 메일 계정(`customer`). 어느 길로
받아도 해석 결과는 같은 `InboundMail` 이다. 어댑터가 구현하지 않은 길은 `NotConnected` 다.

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
type InletKind = Literal["forward", "mailbox"]
type OutletKind = Literal["ours", "customer"]

INLET_LABELS: dict[InletKind, str] = {"forward": "자동 전달", "mailbox": "연결 메일함"}
OUTLET_LABELS: dict[OutletKind, str] = {"ours": "서비스 발송 주소", "customer": "연결한 메일 계정"}


class BadSignature(Exception):
    """서명이 없거나 틀렸다(웹훅 401)."""


class BadPayload(Exception):
    """서명은 맞는데 본문을 해석하지 못했다(웹훅 400)."""


class SendRejected(Exception):
    """서비스가 받지 않았다 — 다시 보내도 같다(주소·내용 문제)."""


class SendUnavailable(Exception):
    """서비스에 닿지 못했다 — 나중에 다시 보낼 수 있다."""


class SendUncertain(Exception):
    """요청은 나갔는데 답을 못 받았다 — 보냈는지 모른다(다시 보내지 않고 `lookup` 으로 가린다)."""


class NotConnected(Exception):
    """고른 받는 길·보내는 길이 이 서비스에 연결되지 않았다 — 저장·보내기를 막는다."""


@dataclass(frozen=True, slots=True)
class Route:
    """받는 길·보내는 길 하나 — 종류 값·이름·이 서비스에서 쓸 수 있는지."""

    kind: str
    label: str
    connected: bool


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
    via: OutletKind = "ours"


class MailService(Protocol):
    def inlets(self) -> tuple[Route, ...]:
        """받는 길 전부(`INLET_LABELS` 순서)와 각 길의 연결 여부."""
        ...

    def outlets(self) -> tuple[Route, ...]:
        """보내는 길 전부(`OUTLET_LABELS` 순서)와 각 길의 연결 여부."""
        ...

    def fetch_mailbox(self, account: str) -> list[InboundMail]:
        """연결된 메일함에서 새 메일을 가져온다. 연결되지 않았으면 `NotConnected`."""
        ...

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
        """`mail.via` 길로 보내고 `Message-ID` 를 돌려준다.

        `SendRejected`·`SendUnavailable`·`SendUncertain`(보냈는지 모름). 연결 안 된 길이면
        아무것도 보내지 않고 `NotConnected`.
        """
        ...

    def lookup(self, message_id: str) -> Lookup:
        """우리가 보낸 `Message-ID` 의 결과 — 보냄·실패·모름."""
        ...


def service() -> MailService:
    """설정이 고른 메일 서비스. 고르지 않았거나 가짜를 막은 환경이면 키트 설정 오류."""
    from mailgate.slots import mail_service

    return mail_service.resolve()


def inlets() -> tuple[Route, ...]:
    """업무 설정이 고를 수 있는 받는 길 목록 — 설정한 메일 서비스에서 얻는다."""
    return service().inlets()


def outlets() -> tuple[Route, ...]:
    """업무 설정이 고를 수 있는 보내는 길 목록 — 설정한 메일 서비스에서 얻는다."""
    return service().outlets()


def ensure_connected(*, inlet: str, outlet: str) -> None:
    """저장 전 확인 — 고른 두 길이 모두 연결돼 있어야 한다. 아니면 `NotConnected`."""
    for kind, routes in ((inlet, inlets()), (outlet, outlets())):
        if not any(r.kind == kind and r.connected for r in routes):
            raise NotConnected(kind)
