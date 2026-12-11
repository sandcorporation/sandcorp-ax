"""웹훅 문지기: 서명 401, 시각 창, 이벤트 id 재전송 막기(갈고리 한 번), 로그인·테넌트 없음."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from django.test import Client, override_settings
from sandcorp_kit.core.clock import FixedClock, use_clock

from accounts.testing import Seat
from mailgate.fake import inbound_body, sign
from mailgate.models import WebhookEvent
from mailgate.tests.hooks import BROKEN, CALLS

T0 = datetime(2026, 12, 10, 1, 0, tzinfo=UTC)
SECRET = "test-only-mail-webhook-secret"
URL = "/hooks/mail/"
pytestmark = pytest.mark.django_db


def _body(**kw: str) -> bytes:
    return inbound_body(
        "normal",
        to=kw.get("to", "acme-ab12cd34@in.example.com"),
        sender="customer@example.com",
        subject=kw.get("subject", "문의"),
        text="본문",
        at=T0,
    )


def _post(
    body: bytes,
    *,
    signed_at: datetime = T0,
    at: datetime = T0,
    secret: str = SECRET,
    client: Client | None = None,
) -> Any:
    with use_clock(FixedClock(at)):
        return (client or Client()).post(
            URL, body, content_type="application/json", headers=sign(secret, body, signed_at)
        )


def test_signed_inbound_reaches_hook_once() -> None:
    response = _post(_body(subject="견적 문의"))
    assert (response.status_code, response.json()) == (200, {"status": "accepted"})
    [(kind, mail, tenant)] = CALLS
    assert (kind, mail.subject, mail.to, mail.spf, mail.dkim) == (
        "inbound",
        "견적 문의",
        ("acme-ab12cd34@in.example.com",),
        True,
        True,
    )
    assert tenant is None


def test_wrong_or_missing_signature_is_401() -> None:
    body = _body()
    assert _post(body, secret="not-the-secret").status_code == 401
    unsigned = Client().post(URL, body, content_type="application/json")
    assert unsigned.status_code == 401
    assert CALLS == []
    assert not WebhookEvent.objects.exists()


def test_time_window_is_five_minutes() -> None:
    inside = _post(_body(), signed_at=T0, at=T0 + timedelta(minutes=5))
    late = _post(_body(), signed_at=T0, at=T0 + timedelta(minutes=5, seconds=1))
    early = _post(_body(), signed_at=T0 + timedelta(minutes=6), at=T0)
    assert (inside.status_code, late.status_code, early.status_code) == (200, 401, 401)
    assert len(CALLS) == 1


def test_same_event_twice_is_200_and_hook_runs_once() -> None:
    body = _body()
    first, second = _post(body), _post(body, at=T0 + timedelta(minutes=1))
    assert (first.status_code, second.status_code) == (200, 200)
    assert second.json() == {"status": "replayed"}
    assert len(CALLS) == 1


def test_event_ids_older_than_a_day_are_cleared() -> None:
    WebhookEvent.objects.create(event_id="old", received_at=T0 - timedelta(hours=24, seconds=1))
    WebhookEvent.objects.create(event_id="recent", received_at=T0 - timedelta(hours=23))
    _post(_body())
    assert set(WebhookEvent.objects.values_list("event_id", flat=True)) - {"old", "recent"}
    assert not WebhookEvent.objects.filter(event_id="old").exists()
    assert WebhookEvent.objects.filter(event_id="recent").exists()


def test_failed_hook_leaves_no_event_so_retry_is_received() -> None:
    body = _body()
    with override_settings(AX_MAIL_HOOKS=BROKEN):
        assert _post(body, client=Client(raise_request_exception=False)).status_code == 500
    assert not WebhookEvent.objects.exists()
    assert _post(body).json() == {"status": "accepted"}
    assert len(CALLS) == 1


def test_delivery_events_reach_delivery_hook() -> None:
    payload = {
        "type": "delivery",
        "event_id": "evt-bounce-1",
        "events": [
            {"kind": "bounce", "message_id": "<a@example.com>", "address": "x@example.com"},
            {"kind": "complaint", "message_id": "<b@example.com>", "address": "y@example.com"},
        ],
    }
    assert _post(json.dumps(payload).encode()).status_code == 200
    [(kind, events, _)] = CALLS
    assert kind == "delivery"
    assert [(e.kind, e.address) for e in events] == [
        ("bounce", "x@example.com"),
        ("complaint", "y@example.com"),
    ]


def test_signed_garbage_is_400() -> None:
    body = json.dumps({"type": "inbound", "event_id": "e1", "mail": {"subject": "x"}}).encode()
    assert _post(body).status_code == 400
    assert CALLS == []


def test_webhook_skips_login_and_tenant(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    assert _post(_body()).status_code == 200  # 세션 없음 — 로그인으로 돌려보내지 않는다
    assert _post(_body(), client=a.client).status_code == 200  # 로그인한 직원 세션이어도
    assert [tenant for _, _, tenant in CALLS] == [None, None]


def test_webhook_is_closed_without_mail_service(settings: Any) -> None:
    kit = {**settings.SANDCORP_KIT, "TESTING": False, "SLOTS": {}, "ADAPTERS": {}}
    with override_settings(SANDCORP_KIT=kit, AX_MAIL_SERVICE=""):
        assert _post(_body()).status_code == 404
    assert CALLS == []
