"""메일함 연결 끊김 표시 e2e(#198): 관리자 메뉴 이름에 「끊김」(넓은 화면·390 메뉴), 띠의
「메일 연결」 링크로 키보드 이동, 직원 한 줄은 390 에서도 가로 넘침 없이."""

from __future__ import annotations

from collections.abc import Generator

import pytest
from playwright.sync_api import Page, expect
from pytest_django.live_server_helper import LiveServer
from sandcorp_kit.core.context import with_tenant

from accounts.testing import Seat, seat
from intake.models import FlowSettings
from intake.tests.mailbox_kit import HELP, providers, stored
from intake.tests.test_mail_cut import STAFF_LINE

pytestmark = [pytest.mark.e2e, pytest.mark.timeout(3, func_only=True)]


@pytest.fixture
def admin(transactional_db: None) -> Generator[Seat]:
    with providers():
        who = seat("alpha", role="admin")
        stored(who, HELP.mail, status="needs_reconnect", reason="invalid_grant")
        yield who


@pytest.fixture
def staff(transactional_db: None) -> Generator[Seat]:
    with providers():
        who = seat("alpha", role="staff")
        line = stored(who, HELP.mail, status="needs_reconnect", reason="invalid_grant")
        with with_tenant(who.tenant):
            FlowSettings.objects.create(flow="quote", mailbox_id=line.pk, mail_route="mailbox")
        yield who


def _open(page: Page, live_server: LiveServer, who: Seat, width: int) -> None:
    page.context.add_cookies(
        [{"name": "sessionid", "value": who.client.cookies["sessionid"].value,
          "url": live_server.url}]
    )  # fmt: skip
    page.set_viewport_size({"width": width, "height": 844})
    page.goto(who.url())
    wide = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
    assert wide <= 0, f"가로 스크롤 {wide}px"


def test_admin_wide_menu_names_cut_and_band_link_by_keyboard(
    page: Page, live_server: LiveServer, admin: Seat
) -> None:
    _open(page, live_server, admin, 1280)
    nav = page.get_by_role("navigation", name="주요 메뉴")
    expect(nav.get_by_role("link", name="메일 연결 끊김", exact=True)).to_be_visible()
    band = page.get_by_role("alert").filter(has_text="메일 연결이 끊겼습니다")
    link = band.get_by_role("link", name="메일 연결", exact=True)
    link.focus()
    expect(link).to_be_focused()
    page.keyboard.press("Enter")
    expect(page).to_have_url(f"{live_server.url}{admin.url('settings/mailbox/')}")


def test_admin_narrow_menu_names_cut(page: Page, live_server: LiveServer, admin: Seat) -> None:
    _open(page, live_server, admin, 390)
    expect(page.get_by_role("alert").filter(has_text="메일 연결이 끊겼습니다")).to_be_visible()
    page.get_by_role("button", name="더보기").focus()
    page.keyboard.press("Enter")
    menu = page.get_by_role("dialog")
    item = menu.get_by_role("link", name="메일 연결 끊김", exact=True)
    expect(item).to_be_visible()
    expect(menu.locator('[data-mark="mail"]')).to_have_text("끊김")  # 점과 글자


def test_staff_sees_one_line_at_390(page: Page, live_server: LiveServer, staff: Seat) -> None:
    _open(page, live_server, staff, 390)
    expect(page.get_by_role("status").filter(has_text=STAFF_LINE)).to_be_visible()
    expect(page.get_by_role("link", name="메일 연결", exact=True)).to_have_count(0)
