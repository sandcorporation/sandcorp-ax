"""거래처 목록 e2e: 390px 에서 키보드로 검색 → 결과 수에 초점 → 줄마다 이름 링크, 옆으로 넘치지
않는다."""

from __future__ import annotations

from collections.abc import Generator

import pytest
from playwright.sync_api import Page, expect
from pytest_django.live_server_helper import LiveServer
from sandcorp_kit.core.context import with_tenant

from accounts.testing import Seat, seat
from orders.models import Customer

pytestmark = [pytest.mark.e2e, pytest.mark.timeout(3, func_only=True)]


@pytest.fixture
def stocked(transactional_db: None) -> Generator[Seat]:
    who = seat("alpha")
    extra = {"마을": "윗마을", "비고": "하차위치는창고뒤쪽" * 6}
    with with_tenant(who.tenant):
        for code, name in (("C001", "김철수"), ("C002", "김철수"), ("C003", "박농원")):
            Customer.objects.create(
                code=code, name=name, phone="010-1234-5678", contact=name, extra=extra
            )
    yield who


def test_search_and_open_by_keyboard_on_a_phone(
    page: Page, live_server: LiveServer, stocked: Seat
) -> None:
    page.set_viewport_size({"width": 390, "height": 844})
    page.context.add_cookies(
        [{"name": "sessionid", "value": stocked.client.cookies["sessionid"].value,
          "url": live_server.url}]
    )  # fmt: skip
    page.goto(stocked.url("customers/"))
    box = page.get_by_role("searchbox", name="검색")
    box.fill("김철수")
    page.keyboard.press("Tab")
    expect(page.get_by_role("button", name="검색")).to_be_focused()
    page.keyboard.press("Enter")
    count = page.get_by_role("status").filter(has_text="곳")
    expect(count).to_have_text("2곳")
    expect(count).to_be_focused()
    table = page.get_by_role("table", name="거래처")
    expect(table.get_by_role("columnheader")).to_have_text(
        ["이름", "코드", "전화", "담당자", "마을", "비고"]
    )
    assert page.evaluate("document.documentElement.scrollWidth") <= 390
    box_overflow = "e => e.scrollWidth - e.clientWidth"
    assert page.locator(".sc-table-scroll").evaluate(box_overflow) <= 0
    links = table.get_by_role("link")
    for i in range(2):
        page.keyboard.press("Tab")
        expect(links.nth(i)).to_be_focused()
    expect(links.nth(1)).to_have_attribute("href", stocked.url("customers/C002/"))
