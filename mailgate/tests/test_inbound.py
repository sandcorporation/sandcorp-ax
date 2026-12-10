"""받는 주소 다시 발급 뒤 옛 주소로 온 메일은 곧바로 거름(#89, 웹훅 갈고리 자리 #85)."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from django.test import Client, override_settings
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant

from accounts.testing import Seat
from mailgate import inbound
from mailgate.fake import inbound_body, sign
from mailgate.models import FilteredMail
from mailgate.tests.hooks import CALLS, GATED
from mailgate.triage import Reason, sender_hash

T0 = datetime(2026, 12, 10, 1, 0, tzinfo=UTC)
SECRET = "test-only-mail-webhook-secret"
pytestmark = pytest.mark.django_db


def _send(to: str) -> int:
    body = inbound_body(
        "normal", to=to, sender="Customer@Example.com", subject="문의", text="본문", at=T0
    )
    with use_clock(FixedClock(T0)), override_settings(AX_MAIL_HOOKS=GATED):
        r = Client().post(
            "/hooks/mail/", body, content_type="application/json", headers=sign(SECRET, body, T0)
        )
    return r.status_code


def test_old_address_is_filtered_right_after_reissue(two_tenants: tuple[Seat, Seat]) -> None:
    a, b = two_tenants
    with with_tenant(a.tenant):
        old = inbound.issue("quote_mail").address
        new = inbound.reissue("quote_mail").address

    assert _send(old) == 200
    assert CALLS == []
    with with_tenant(a.tenant):
        [row] = FilteredMail.objects.all()
        assert (row.flow, row.reason, row.sender_hash) == (
            "quote_mail",
            Reason.RETIRED,
            sender_hash("customer@example.com"),
        )
    with with_tenant(b.tenant):
        assert not FilteredMail.objects.exists()

    assert _send(new) == 200
    [(kind, mail, _)] = CALLS
    assert (kind, mail.to) == ("inbound", (new,))
    with with_tenant(a.tenant):
        assert FilteredMail.objects.count() == 1


def test_route_prefers_live_address_and_ignores_strangers(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    with with_tenant(a.tenant):
        live = inbound.issue("quote_mail").address
    routed = inbound.route([f"<{live.upper()}>", "someone@example.com"])
    assert routed is not None and (routed.tenant, routed.flow, routed.retired) == (
        a.tenant,
        "quote_mail",
        False,
    )
    assert inbound.route(["someone@example.com"]) is None
