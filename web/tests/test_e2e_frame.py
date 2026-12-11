"""공통 틀(#261): 390px 아래 탭·서랍(키보드 포함), 회사 전환·계정 팝업, 다크 모드 한 화면."""

import pytest
from playwright.sync_api import Page, expect
from pytest_django.live_server_helper import LiveServer

from accounts.testing import Seat, seat
from web.tests.test_frame import _join

pytestmark = [pytest.mark.e2e, pytest.mark.timeout(3, func_only=True)]


@pytest.fixture
def staff(transactional_db: None) -> Seat:
    return seat("alpha", role="staff")


def _open(page: Page, live_server: LiveServer, who: Seat, width: int) -> None:
    page.context.add_cookies(
        [{"name": "sessionid", "value": who.client.cookies["sessionid"].value,
          "url": live_server.url}]
    )  # fmt: skip
    page.set_viewport_size({"width": width, "height": 844})
    page.goto(who.url())


def _inside(page: Page, selector: str) -> bool:
    return bool(
        page.evaluate("s => document.querySelector(s).contains(document.activeElement)", selector)
    )


def test_drawer_opens_from_more_tab_by_keyboard_and_closes_with_esc(
    page: Page, live_server: LiveServer, staff: Seat
) -> None:
    _open(page, live_server, staff, 390)
    more = page.get_by_role("button", name="더보기")
    more.focus()
    page.keyboard.press("Enter")
    drawer = page.get_by_role("dialog")
    expect(drawer).to_be_visible()
    assert _inside(page, "#ax-menu")  # 열면 초점이 서랍 안
    assert drawer.get_by_role("link", name="확인할 건").get_attribute("aria-current") == "page"
    page.keyboard.press("Escape")
    expect(drawer).to_be_hidden()
    expect(more).to_be_focused()  # 닫으면 연 단추로


def test_drawer_closes_on_outside_press(page: Page, live_server: LiveServer, staff: Seat) -> None:
    _open(page, live_server, staff, 800)  # 서랍이 화면을 다 덮지 않는 폭
    page.get_by_role("button", name="메뉴").click()
    drawer = page.get_by_role("dialog")
    expect(drawer).to_be_visible()
    page.mouse.click(10, 400)  # 서랍 바깥
    expect(drawer).to_be_hidden()


def test_tabs_mark_current_page(page: Page, live_server: LiveServer, staff: Seat) -> None:
    _open(page, live_server, staff, 390)
    tabs = page.get_by_role("navigation", name="아래 탭")
    expect(tabs.get_by_role("link", name="확인할 건")).to_have_attribute("aria-current", "page")


def test_company_and_account_popups_by_keyboard(page: Page, live_server: LiveServer) -> None:
    who = seat("alpha", role="staff")
    _join(who.user, "bravo")
    _open(page, live_server, who, 1280)
    org = page.get_by_role("group", name="내 회사")
    button = page.get_by_label("회사 전환: alpha 상사")
    button.focus()
    page.keyboard.press("Enter")
    expect(org).to_be_visible()
    expect(org.get_by_role("link", name="alpha 상사")).to_have_attribute("aria-current", "true")
    expect(org.get_by_role("link", name="bravo 상사")).to_be_visible()
    page.keyboard.press("Escape")
    expect(org).to_be_hidden()
    expect(button).to_be_focused()
    page.get_by_label("계정:", exact=False).click()
    expect(page.get_by_role("group", name="계정")).to_be_visible()
    assert page.get_by_role("group", name="내 회사").is_hidden()  # 하나만 열린다


def test_dark_mode_uses_tokens_on_the_frame(
    page: Page, live_server: LiveServer, staff: Seat
) -> None:
    _open(page, live_server, staff, 1280)
    light = page.evaluate("getComputedStyle(document.querySelector('.sc-sidenav')).backgroundColor")
    page.emulate_media(color_scheme="dark")
    dark = page.evaluate("getComputedStyle(document.querySelector('.sc-sidenav')).backgroundColor")
    assert light != dark
    page.set_viewport_size({"width": 390, "height": 844})
    bar = page.evaluate("getComputedStyle(document.querySelector('.ax-tabs')).backgroundColor")
    assert bar != "rgb(255, 255, 255)"
