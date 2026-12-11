"""메일함 연결이 끊긴 동안 관리자 메뉴 점·「끊김」, 관리자 띠, 직원 한 줄(문의 응대를 켠 테넌트만) —
Slack 알림 멈춤(#165)과 같은 꼴(#198, 명세 #101 「끊김 표시」)."""

from __future__ import annotations

from collections.abc import Generator

import pytest
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.mailbox.models import MailConnection

from accounts.testing import Seat, seat
from intake.models import FlowSettings
from intake.tests.mailbox_kit import HELP, providers, stored

ADMIN_BAND = "메일 연결이 끊겼습니다"
STAFF_LINE = "메일 연결이 끊겨 연결한 메일함으로 받고 보내는 메일이 멈춰 있습니다"
MARK = 'data-mark="mail"'


@pytest.fixture(autouse=True)
def _kit() -> Generator[None]:
    with providers():
        yield


def _page(who: Seat) -> str:
    return who.client.get(who.url()).content.decode()


def _cut(who: Seat) -> MailConnection:
    return stored(who, HELP.mail, status="needs_reconnect", reason="invalid_grant")


def _mail_on(who: Seat) -> None:
    with with_tenant(who.tenant):
        FlowSettings.objects.create(flow="quote", enabled=True)


def test_admin_sees_band_and_menu_mark_until_reconnected(db: None) -> None:
    admin = seat("alpha", role="admin")
    line = _cut(admin)
    page = _page(admin)
    assert ADMIN_BAND in page and STAFF_LINE not in page
    menu = (
        f'<span class="sc-sidenav-label">메일 연결</span>'
        f'<span class="sc-badge sc-badge--warning ax-dot" {MARK}>끊김</span>'
    )
    assert menu in page
    assert f'<a class="ax-link" href="{admin.url("settings/mailbox/")}">메일 연결</a>' in page
    assert '메일 연결<span class="sc-visually-hidden"> 끊김</span></a>' in page  # 좁은 화면 메뉴
    with with_tenant(admin.tenant):
        MailConnection.objects.filter(pk=line.pk).update(status="connected")
    page = _page(admin)
    assert ADMIN_BAND not in page and MARK not in page and "끊김" not in page


def test_staff_line_only_when_mail_is_on(db: None) -> None:
    staff = seat("alpha", role="staff")
    _cut(staff)
    page = _page(staff)
    assert STAFF_LINE not in page and ADMIN_BAND not in page and MARK not in page
    _mail_on(staff)
    page = _page(staff)
    assert STAFF_LINE in page and ADMIN_BAND not in page and MARK not in page
    assert "settings/mailbox/" not in page


def test_user_disconnected_and_other_tenant_show_nothing(db: None) -> None:
    admin = seat("alpha", role="admin")
    stored(admin, HELP.mail, status="disconnected")
    other = seat("beta", role="admin")
    _cut(other)
    page = _page(admin)
    assert ADMIN_BAND not in page and MARK not in page
    assert ADMIN_BAND in _page(other)
