"""단어지도 e2e: 390px 에서 키보드로 검색 → 지우기 확인 → 전체로, 옆으로 넘치지 않는다."""

from __future__ import annotations

from collections.abc import Generator

import pytest
from playwright.sync_api import Page, expect
from pytest_django.live_server_helper import LiveServer
from sandcorp_kit.core.context import with_tenant

from accounts.testing import Seat, seat
from orders.models import Customer, Product, Word

pytestmark = [pytest.mark.e2e, pytest.mark.timeout(3, func_only=True)]


@pytest.fixture
def stocked(transactional_db: None) -> Generator[Seat]:
    who = seat("alpha")
    with with_tenant(who.tenant):
        Customer.objects.create(code="C001", name="한들농원")
        Product.objects.create(code="W1", name="흰 비닐", unit="롤")
        for word in ("하얀거", "그때그비닐"):
            Word.objects.create(
                kind="item", word=word, key=word, code="W1", customer="C001", source="staff"
            )
    yield who


def test_search_delete_and_promote_by_keyboard_on_a_phone(
    page: Page, live_server: LiveServer, stocked: Seat
) -> None:
    page.set_viewport_size({"width": 390, "height": 844})
    page.context.add_cookies(
        [{"name": "sessionid", "value": stocked.client.cookies["sessionid"].value,
          "url": live_server.url}]
    )  # fmt: skip
    page.goto(live_server.url + stocked.url("words/"))
    page.get_by_role("searchbox", name="검색").fill("비닐")
    page.keyboard.press("Enter")
    expect(page.get_by_role("status").filter(has_text="개")).to_be_focused()
    page.get_by_role("link", name="하얀거 지우기").press("Enter")
    ask = page.get_by_role("alertdialog")
    expect(ask.get_by_role("link", name="그대로 두기")).to_be_focused()
    page.keyboard.press("Escape")
    expect(page.get_by_role("link", name="하얀거 지우기")).to_be_focused()
    page.get_by_role("link", name="하얀거 고치기").press("Enter")
    expect(page.get_by_role("textbox", name="말")).to_be_focused()
    assert page.evaluate("document.documentElement.scrollWidth") <= 390
    page.keyboard.press("Escape")
    page.get_by_role("button", name="하얀거 전체로 올리기").press("Enter")
    expect(page.get_by_role("status").filter(has_text="전체로 올림")).to_be_visible()
    expect(page.get_by_role("link", name="하얀거 고치기").nth(1)).to_be_focused()
    assert page.evaluate("document.documentElement.scrollWidth") <= 390
