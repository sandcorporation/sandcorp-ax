"""좁은 화면에서도 메뉴 이름과 남은 수가 보인다(#68)."""

import pytest
from playwright.sync_api import Page, expect
from pytest_django.live_server_helper import LiveServer

from accounts.testing import Seat, seat

pytestmark = [pytest.mark.e2e, pytest.mark.timeout(3, func_only=True)]


@pytest.fixture
def staff(transactional_db: None) -> Seat:
    return seat("alpha", role="staff")


def test_narrow_menu_shows_names_and_counts(
    page: Page, live_server: LiveServer, staff: Seat
) -> None:
    page.context.add_cookies(
        [{"name": "sessionid", "value": staff.client.cookies["sessionid"].value,
          "url": live_server.url}]
    )  # fmt: skip
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto(staff.url())
    expect(
        page.get_by_role("button", name="메뉴")
    ).to_be_hidden()  # 여는 단추는 아래 「더보기」 하나(#271-1)
    opener = page.get_by_role("button", name="더보기")
    box = opener.bounding_box()
    assert box and box["width"] >= 44 and box["height"] >= 44
    opener.click()
    menu = page.get_by_role("dialog")
    inbox = menu.get_by_role("link", name="확인할 건")
    expect(inbox).to_be_visible()
    expect(inbox).to_have_attribute("aria-current", "page")
    row = menu.get_by_role("listitem").filter(has_text="확인할 건")
    expect(row.locator(".sc-badge")).to_have_text("0건")
    box = menu.bounding_box()
    assert box
    page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] - 4)  # 서랍 안 빈 여백
    expect(menu).to_be_visible()
    menu.get_by_role("button", name="닫기").click()
    expect(menu).to_be_hidden()


def test_wide_screen_keeps_side_menu_only(page: Page, live_server: LiveServer, staff: Seat) -> None:
    page.context.add_cookies(
        [{"name": "sessionid", "value": staff.client.cookies["sessionid"].value,
          "url": live_server.url}]
    )  # fmt: skip
    page.set_viewport_size({"width": 1280, "height": 800})
    page.goto(staff.url())
    expect(page.get_by_role("button", name="메뉴")).to_be_hidden()
