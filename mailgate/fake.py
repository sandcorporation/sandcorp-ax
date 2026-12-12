"""가짜 메일 서비스 — 시험·검토 환경용. 실제 서비스와 같은 인터페이스(`MailService`).

웹훅 꼴: 본문 JSON `{"type": "inbound"|"delivery", "event_id", "mail"|"events"}`, 머리
`X-Fake-Mail-Signature: t=<에폭 초>,v1=<hex HMAC-SHA256(키, "<t>." + 본문)>`. 키는 계정 옵션
`WEBHOOK_SECRET`. 보낸 메일은 `FakeSent` 줄로 남아 다른 프로세스(관리 명령)도 본다.

받는 길은 자동 전달, 보내는 길은 서비스 발송 주소만 연결돼 있다. 연결 메일함·연결한 메일 계정은
자리만 있어 `NotConnected` 다. 시험은 `seed_mailbox` 로 메일함에 웹훅과 같은 `mail` 객체를 넣어
연결 메일함 길의 해석 꼴을 본다.
"""

from __future__ import annotations

import hashlib
import hmac
import json
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any, ClassVar

from django.db import transaction
from django.db.models import F
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.ext import Adapter
from sandcorp_kit.core.ids import new_ulid

from mailgate.models import FakeFault, FakeSent
from mailgate.service import (
    INLET_LABELS,
    OUTLET_LABELS,
    BadPayload,
    BadSignature,
    DeliveryEvent,
    InboundMail,
    InletKind,
    Lookup,
    NotConnected,
    OutgoingMail,
    OutletKind,
    Route,
    SendRejected,
    SendUnavailable,
    SendUncertain,
    Signed,
)
from mailgate.triage import FORWARDING_SENDERS

SIGNATURE_HEADER = "X-Fake-Mail-Signature"


def signature(secret: str, at: int, body: bytes) -> str:
    return hmac.new(secret.encode(), f"{at}.".encode() + body, hashlib.sha256).hexdigest()


def sign(secret: str, body: bytes, at: datetime) -> dict[str, str]:
    """웹훅 요청 머리 — 가짜 서비스가 보내는 것과 같다."""
    t = int(at.timestamp())
    return {SIGNATURE_HEADER: f"t={t},v1={signature(secret, t, body)}"}


def _parse_header(value: str) -> tuple[int, str] | None:
    parts = dict(p.split("=", 1) for p in value.split(",") if "=" in p)
    t, v1 = parts.get("t", ""), parts.get("v1", "")
    if not t.isdigit() or not v1:
        return None
    return int(t), v1


def _json(body: bytes) -> dict[str, Any]:
    try:
        data = json.loads(body)
    except ValueError as e:
        raise BadPayload("JSON 이 아니다") from e
    if not isinstance(data, dict):
        raise BadPayload("본문은 객체다")
    return data


def _date(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def _mail(mail: object) -> InboundMail:
    """웹훅·메일함이 함께 쓰는 `mail` 객체 → 메일. 칸이 모자라면 `BadPayload`."""
    if not isinstance(mail, dict):
        raise BadPayload("mail 이 없다")
    try:
        return InboundMail(
            message_id=str(mail.get("message_id", "")),
            sender=str(mail["from"]),
            sender_name=str(mail.get("from_name", "")),
            to=tuple(str(a) for a in mail["to"]),
            subject=str(mail.get("subject", "")),
            date=_date(mail.get("date")),
            text=str(mail.get("text", "")),
            html=str(mail.get("html", "")),
            headers=tuple((str(k), str(v)) for k, v in mail.get("headers", [])),
            spam=bool(mail.get("spam", False)),
            spf=mail.get("spf") == "pass",
            dkim=mail.get("dkim") == "pass",
            envelope_from=str(mail.get("envelope_from", "")),
        )
    except (KeyError, TypeError, ValueError) as e:
        raise BadPayload("mail 칸이 모자라다") from e


# 시험이 채우는 가짜 메일함 — 계정 → 아직 가져가지 않은 `mail` 객체들. 프로세스 안에서만.
_MAILBOXES: dict[str, list[dict[str, Any]]] = {}


def seed_mailbox(account: str, mail: dict[str, Any]) -> None:
    _MAILBOXES.setdefault(account, []).append(mail)


def clear_mailboxes() -> None:
    _MAILBOXES.clear()


class FakeMailService(Adapter):
    name: ClassVar[str] = "fake"
    fake: ClassVar[bool] = True
    connected_inlets: ClassVar[frozenset[InletKind]] = frozenset({"forward"})
    connected_outlets: ClassVar[frozenset[OutletKind]] = frozenset({"ours"})

    @property
    def secret(self) -> str:
        return self.option("WEBHOOK_SECRET")

    def verify(self, headers: Mapping[str, str], body: bytes) -> Signed:
        lowered = {k.lower(): v for k, v in headers.items()}
        parsed = _parse_header(lowered.get(SIGNATURE_HEADER.lower(), ""))
        if parsed is None or not self.secret:
            raise BadSignature("서명 머리가 없다")
        t, v1 = parsed
        if not hmac.compare_digest(signature(self.secret, t, body), v1):
            raise BadSignature("서명이 틀렸다")
        data = _json(body)
        kind, event_id = data.get("type"), data.get("event_id")
        if kind not in ("inbound", "delivery") or not isinstance(event_id, str) or not event_id:
            raise BadPayload("type·event_id 가 없다")
        return Signed(event_id=event_id, at=datetime.fromtimestamp(t, UTC), kind=kind)

    def inlets(self) -> tuple[Route, ...]:
        return tuple(
            Route(k, label, k in self.connected_inlets) for k, label in INLET_LABELS.items()
        )

    def outlets(self) -> tuple[Route, ...]:
        return tuple(
            Route(k, label, k in self.connected_outlets) for k, label in OUTLET_LABELS.items()
        )

    def parse_inbound(self, body: bytes) -> InboundMail:
        return _mail(_json(body).get("mail"))

    def fetch_mailbox(self, account: str) -> list[InboundMail]:
        if account not in _MAILBOXES:
            raise NotConnected("mailbox")
        return [_mail(m) for m in _MAILBOXES.pop(account)]

    def parse_delivery(self, body: bytes) -> list[DeliveryEvent]:
        events = _json(body).get("events")
        if not isinstance(events, list):
            raise BadPayload("events 가 없다")
        try:
            return [
                DeliveryEvent(
                    kind="complaint" if e["kind"] == "complaint" else "bounce",
                    message_id=str(e["message_id"]),
                    address=str(e["address"]),
                    reason=str(e.get("reason", "")),
                    permanent=bool(e.get("permanent", True)),
                )
                for e in events
            ]
        except (KeyError, TypeError) as e:
            raise BadPayload("events 칸이 모자라다") from e

    def send(self, mail: OutgoingMail) -> str:
        if mail.via not in self.connected_outlets:
            raise NotConnected(mail.via)
        fault = _take_fault()
        if fault == FakeFault.Kind.REJECTED:
            raise SendRejected("가짜: 받는 이 주소를 받지 않음")
        if fault == FakeFault.Kind.UNAVAILABLE:
            raise SendUnavailable("가짜: 메일 서비스에 닿지 못함")
        domain = mail.from_addr.rpartition("@")[2] or "example.invalid"
        message_id = mail.message_id or f"<{new_ulid().lower()}@{domain}>"
        FakeSent.objects.create(
            state=FakeSent.State.UNKNOWN if fault == FakeFault.Kind.CRASH else FakeSent.State.SENT,
            message_id=message_id,
            sent_at=now(),
            from_name=mail.from_name,
            from_addr=mail.from_addr,
            to=mail.to,
            reply_to=mail.reply_to,
            subject=mail.subject,
            text=mail.text,
            headers=dict(mail.headers),
        )
        if fault == FakeFault.Kind.CRASH:
            raise SendUncertain("가짜: 보낸 뒤 답을 못 받음")
        return message_id

    def lookup(self, message_id: str) -> Lookup:
        state = FakeSent.objects.filter(message_id=message_id).values_list("state", flat=True)
        found = state.first()
        if found == FakeSent.State.SENT:
            return "sent"
        if found == FakeSent.State.FAILED:
            return "failed"
        return "unknown"


def _take_fault() -> str:
    """걸어 둔 고장 하나를 쓴다(`fake_mail fail`). 없으면 빈 글."""
    with transaction.atomic():
        fault = FakeFault.objects.select_for_update().filter(remaining__gt=0).first()
        if fault is None:
            return ""
        FakeFault.objects.filter(pk=fault.pk).update(remaining=F("remaining") - 1)
        return fault.kind


def delivery_body(
    kind: str, *, message_id: str, address: str, reason: str = "", permanent: bool = True
) -> bytes:
    """반송(`bounce`)·수신 거부(`complaint`) 한 건의 웹훅 본문. 이벤트 id 는 새로 만든다."""
    event = {
        "kind": kind,
        "message_id": message_id,
        "address": address,
        "reason": reason,
        "permanent": permanent,
    }
    payload = {"type": "delivery", "event_id": new_ulid(), "events": [event]}
    return json.dumps(payload, ensure_ascii=False).encode()


FORWARDING_SENDER = min(FORWARDING_SENDERS)  # 거름이 아는 전달 확인 주소 중 하나
KINDS = ("normal", "fwd", "auto-reply", "spam", "loop", "forwarding", "replay", "bad-signature")


def inbound_body(
    kind: str,
    *,
    to: str,
    sender: str,
    subject: str,
    text: str,
    at: datetime,
    via: str = "",
    in_reply_to: str = "",
) -> bytes:
    """검토용 인바운드 한 통의 웹훅 본문(`KINDS` 중 하나). 이벤트 id 는 새로 만든다.

    `via` 는 자동 전달한 문의 주소(envelope 발신자·`X-Forwarded-For`), `in_reply_to` 는 고객
    재답장이 잇는 `Message-ID`(`In-Reply-To`·`References`).
    """
    headers: list[tuple[str, str]] = []
    if via:
        headers.append(("X-Forwarded-For", f"{via} {to}"))
    if in_reply_to:
        headers += [("In-Reply-To", in_reply_to), ("References", in_reply_to)]
    spam = False
    if kind == "fwd":
        subject = f"Fwd: {subject}"
    elif kind == "auto-reply":
        headers.append(("Auto-Submitted", "auto-replied"))
    elif kind == "spam":
        spam = True
    elif kind == "loop":
        headers.append(("X-AX-Reply", "1"))
    elif kind == "forwarding":
        sender = FORWARDING_SENDER
        subject = "(#123456789) 전달 확인"
        text = "확인 코드: 123456789\nhttps://mail-settings.example.com/confirm?code=123456789"
    domain = to.rpartition("@")[2] or "example.invalid"
    mail = {
        "message_id": f"<{new_ulid().lower()}@{sender.rpartition('@')[2] or domain}>",
        "from": sender,
        "from_name": "",
        "to": [to],
        "subject": subject,
        "date": at.isoformat(),
        "text": text,
        "headers": headers,
        "spam": spam,
        "spf": "pass",
        "dkim": "pass",
        "envelope_from": via or sender,
    }
    payload = {"type": "inbound", "event_id": new_ulid(), "mail": mail}
    return json.dumps(payload, ensure_ascii=False).encode()
