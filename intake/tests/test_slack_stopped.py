"""Slack 알림이 멈춘 것(다시 연결 필요)을 관리자 띠·메뉴 표시·직원 한 줄로 보인다(#165)."""

from __future__ import annotations

from collections.abc import Generator

import pytest

from accounts.testing import Seat, seat
from intake import slack_link
from intake.tests.slack_fake import FakeSlack

ADMIN_BAND = "Slack 알림이 멈췄습니다"
STAFF_LINE = "Slack 알림이 멈춰 있어 새 건은 웹에서 확인하세요"
MARK = 'data-mark="slack"'


@pytest.fixture
def slack() -> Generator[FakeSlack]:
    fake = FakeSlack()
    old = slack_link.use(fake)
    yield fake
    slack_link.use(old)


def _page(who: Seat) -> str:
    return who.client.get(who.url()).content.decode()


def test_admin_sees_band_with_link_and_menu_mark_until_reconnected(
    db: None, slack: FakeSlack
) -> None:
    admin = seat("alpha", role="admin")
    slack.state = "revoked"
    page = _page(admin)
    assert ADMIN_BAND in page and MARK in page and STAFF_LINE not in page
    assert admin.url("settings/flow/") + "#sl-h" in page
    slack.state = "on"
    page = _page(admin)
    assert ADMIN_BAND not in page and MARK not in page


def test_staff_sees_one_line_without_buttons(db: None, slack: FakeSlack) -> None:
    staff = seat("alpha", role="staff")
    slack.state = "revoked"
    page = _page(staff)
    assert STAFF_LINE in page and "관리자에게 알려 주세요" in page
    assert ADMIN_BAND not in page and MARK not in page
    assert "settings/flow/#sl-h" not in page


def test_never_connected_shows_nothing(db: None, slack: FakeSlack) -> None:
    slack.state = "none"
    for who in (seat("alpha", role="admin"), seat("alpha", role="staff")):
        page = _page(who)
        assert ADMIN_BAND not in page and STAFF_LINE not in page and MARK not in page
