"""붙여넣은 원문이 그 테넌트 원장에 시각과 함께 남고, 다른 테넌트에는 0건."""

from datetime import UTC, datetime

from django.test import Client
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant

from accounts.testing import Seat, assert_closed, assert_isolated
from orders.models import LedgerEntry, Paste

AT = datetime(2026, 4, 14, 5, 52, tzinfo=UTC)
SCREENS = ["", "api/pastes"]


def test_paste_lands_in_ledger_with_time(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    with use_clock(FixedClock(AT)):
        response = a.client.post(a.url(), {"text": "상토 삼십포\n고추말뚝 오백개"})
    assert response.status_code == 303
    with with_tenant(a.tenant):
        paste = Paste.objects.get()
        entry = LedgerEntry.objects.get(action="pasted")
    assert (paste.text, paste.pasted_at, paste.pasted_by_id) == (
        "상토 삼십포\n고추말뚝 오백개",
        AT,
        a.user.pk,
    )
    assert (entry.action, entry.at, entry.paste_id) == ("pasted", AT, paste.pk)
    assert "상토 삼십포" in a.client.get(a.url()).content.decode()


def test_paste_requires_login(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    assert Client().post(a.url(), {"text": "x"}).status_code == 302
    assert Client().get(a.url("api/pastes")).status_code == 401


def test_tenant_a_paste_is_invisible_to_tenant_b(two_tenants: tuple[Seat, Seat]) -> None:
    a, b = two_tenants
    a.client.post(a.url(), {"text": "알파만의 원문 진딧물약 세병"})
    assert_isolated(b, SCREENS, ["알파만의 원문"])
    assert_closed(b, a, SCREENS)
    assert (
        a.client.get(a.url("api/pastes")).json()["items"][0]["text"]
        == "알파만의 원문 진딧물약 세병"
    )
