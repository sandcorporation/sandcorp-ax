"""받는 길·보내는 길: 목록은 어댑터에서, 연결 메일함은 웹훅과 같은 해석 꼴, 안 된 길은 막는다."""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import UTC, datetime

import pytest

from mailgate import fake
from mailgate.models import FakeSent
from mailgate.service import (
    NotConnected,
    OutgoingMail,
    ensure_connected,
    inlets,
    outlets,
    service,
)

AT = datetime(2026, 12, 10, 9, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _mailboxes() -> Iterator[None]:
    fake.clear_mailboxes()
    yield
    fake.clear_mailboxes()


def test_route_lists_come_from_the_adapter() -> None:
    assert [(r.kind, r.label, r.connected) for r in inlets()] == [
        ("forward", "자동 전달", True),
        ("mailbox", "연결 메일함", False),
    ]
    assert [(r.kind, r.label, r.connected) for r in outlets()] == [
        ("ours", "서비스 발송 주소", True),
        ("customer", "연결한 메일 계정", False),
    ]


def test_mailbox_mail_has_the_same_shape_as_webhook_mail() -> None:
    body = fake.inbound_body(
        "auto-reply",
        to="acme-ab12cd34@in.example.com",
        sender="customer@example.com",
        subject="문의",
        text="본문",
        at=AT,
    )
    fake.seed_mailbox("acme@example.com", json.loads(body)["mail"])
    svc = service()
    assert svc.fetch_mailbox("acme@example.com") == [svc.parse_inbound(body)]
    with pytest.raises(NotConnected):
        svc.fetch_mailbox("acme@example.com")


def test_save_refuses_unconnected_routes() -> None:
    ensure_connected(inlet="forward", outlet="ours")
    for inlet, outlet in [("mailbox", "ours"), ("forward", "customer"), ("forward", "nope")]:
        with pytest.raises(NotConnected):
            ensure_connected(inlet=inlet, outlet=outlet)


@pytest.mark.django_db
def test_send_via_customer_account_sends_nothing() -> None:
    mail = OutgoingMail(
        from_name="에이크미",
        from_addr="reply@example.com",
        to="customer@example.com",
        subject="Re: 문의",
        text="답장",
        via="customer",
    )
    with pytest.raises(NotConnected):
        service().send(mail)
    assert not FakeSent.objects.exists()
