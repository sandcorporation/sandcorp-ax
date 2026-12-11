"""좁은 화면(390) 아래 탭(#261, 앞서 #203 위쪽 띠): 탭마다 보이는 이름이 낭독기 이름에 들어 있고
터치 44px 이상이며, 서랍에서 업무(주문·문의 응대)마다 아이콘이 다르다."""

from __future__ import annotations

from collections.abc import Generator
from pathlib import Path

import pytest
from playwright.sync_api import Page, expect
from pytest_django.live_server_helper import LiveServer
from sandcorp_kit.core.context import with_tenant

from accounts.testing import Seat, seat
from intake.models import FlowDef, FlowSettings
from intake.tests.test_mail_in import FIELDS

pytestmark = [pytest.mark.e2e, pytest.mark.timeout(3, func_only=True)]
SHOT = Path("test-results") / "nav-tabs-390.png"


@pytest.fixture
def staff(transactional_db: None) -> Generator[Seat]:
    """주문과 문의 응대(메일 답장) 두 업무가 켜진 가게의 직원."""
    who = seat("alpha", role="staff")
    with with_tenant(who.tenant):
        FlowDef.objects.create(
            key="inquiry", name="문의 응대", source="mail", target="mail_reply", fields=FIELDS
        )
        FlowSettings.objects.create(flow="orders", enabled=True)
        FlowSettings.objects.create(flow="inquiry", enabled=True)
    yield who


def test_narrow_tabs_show_names_and_flows_differ(
    page: Page, live_server: LiveServer, staff: Seat
) -> None:
    page.context.add_cookies(
        [{"name": "sessionid", "value": staff.client.cookies["sessionid"].value,
          "url": live_server.url}]
    )  # fmt: skip
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto(staff.url())
    tabs = page.get_by_role("navigation", name="아래 탭")
    expect(tabs).to_be_visible()
    expect(page.get_by_role("navigation", name="주요 메뉴")).to_be_hidden()  # 옆 메뉴는 숨는다
    items = tabs.locator(".ax-tab")
    assert items.count() == 4
    for i in range(items.count()):
        item = items.nth(i)
        label = item.locator(".ax-tab-label")
        box = item.bounding_box()
        assert box and box["height"] >= 44 and box["width"] >= 44, label.inner_text()
        assert label.bounding_box(), label.inner_text()  # 보이는 이름
        assert label.inner_text() in (item.get_attribute("aria-label") or item.inner_text())
    page.get_by_role("button", name="더보기").click()
    drawer = page.get_by_role("dialog")
    order = drawer.get_by_role("link", name="주문", exact=True)
    inquiry = drawer.get_by_role("link", name="문의 응대", exact=True)
    assert order.locator("svg").inner_html() != inquiry.locator("svg").inner_html()
    wide = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
    assert wide <= 0, f"가로 스크롤 {wide}px"
    page.screenshot(path=SHOT)
