"""메일함 공급자 키가 없을 때(#256) — 설정된 공급자 단추만 보이고, 없으면 빈 상태 하나."""

from __future__ import annotations

import pytest
from sandcorp_kit.mailbox import service

from accounts.testing import Seat, seat
from intake.tests.mailbox_kit import PAGE, providers

EMPTY = "메일함 연결이 설정되지 않았습니다"


@pytest.fixture
def admin(db: None) -> Seat:
    return seat("alpha", role="admin")


def _page(who: Seat) -> str:
    r = who.client.get(who.url(PAGE))
    assert r.status_code == 200
    return r.content.decode()


def _only(monkeypatch: pytest.MonkeyPatch, *names: str) -> None:
    monkeypatch.setattr(service, "configured_providers", lambda: list(names))


def test_only_configured_provider_button_shows(
    admin: Seat, monkeypatch: pytest.MonkeyPatch
) -> None:
    _only(monkeypatch, "google")
    html = _page(admin)
    assert 'name="provider" value="google"' in html
    assert 'name="provider" value="microsoft"' not in html
    assert EMPTY not in html


def test_no_provider_shows_one_empty_state(admin: Seat, monkeypatch: pytest.MonkeyPatch) -> None:
    _only(monkeypatch)
    html = _page(admin)
    assert html.count(EMPTY) == 1
    assert 'name="provider"' not in html


def test_not_configured_callback_reads_as_error_notice(
    admin: Seat, monkeypatch: pytest.MonkeyPatch
) -> None:
    with providers():
        r = admin.client.post(admin.url(PAGE), {"action": "connect", "provider": "microsoft"})
        assert r.status_code == 303
        back = admin.client.get(
            "/mailbox/back/",
            {"mailbox": "error", "reason": "mailbox_not_configured", "intent": "connect"},
        )
        assert back.status_code == 303
        html = admin.client.get(back["Location"]).content.decode()
    assert EMPTY in html
    assert "공급자가 응답하지 않았습니다" not in html
