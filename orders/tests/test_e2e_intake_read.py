"""붙여넣기 → 읽는 중 → 화면이 스스로 채워진다(#443). 거래처를 고르면 다시 읽는다(#444)."""

from __future__ import annotations

import pytest
from playwright.sync_api import Page, expect
from pytest_django.live_server_helper import LiveServer
from sandcorp_kit.ai.providers import FakeProvider
from sandcorp_kit.ai.slots import llm_provider

from accounts.testing import seat
from orders.tests.test_confirm_box import _load
from orders.tests.test_intake_read import TEXT, _one_case, _two_lines, _work

pytestmark = [pytest.mark.e2e, pytest.mark.timeout(3, func_only=True)]


def test_the_card_fills_by_itself_after_a_paste(
    page: Page, live_server: LiveServer, transactional_db: None
) -> None:
    who = seat("alpha")
    _load(who)
    session = who.client.cookies["sessionid"].value
    page.context.add_cookies([{"name": "sessionid", "value": session, "url": live_server.url}])
    page.clock.install()  # 화면이 2초마다 묻는 것을 당긴다
    page.goto(live_server.url + who.url())
    page.locator("#paste").fill(TEXT)
    page.get_by_role("button", name="건별로 나누기").click()
    by_hand = page.get_by_role("button", name="손으로 채우기")
    expect(by_hand).to_be_visible()

    fake = FakeProvider().script(_one_case(), _two_lines())
    _work(fake)
    page.clock.run_for(2000)
    expect(page.get_by_text("품목 읽는 중").first).to_be_visible()
    _work(fake)
    page.clock.run_for(2000)
    expect(page.get_by_text("원문 「두포」")).to_be_visible()
    expect(by_hand).to_have_count(0)


def test_picking_a_customer_reads_the_items_again(
    page: Page, live_server: LiveServer, transactional_db: None
) -> None:
    who = seat("alpha")
    _load(who)
    session = who.client.cookies["sessionid"].value
    page.context.add_cookies([{"name": "sessionid", "value": session, "url": live_server.url}])
    fake = FakeProvider().script(_one_case(), _two_lines())
    with llm_provider.override({"fake": fake}):
        assert who.client.post(who.url(), {"text": TEXT}).status_code == 303
    _work(fake)
    _work(fake)
    page.goto(live_server.url + who.url())
    first = page.locator('input[name="customer"][value="C004"]')  # 같은 이름이 둘이라 후보
    locked = page.get_by_role("button", name="손으로 채우기")

    # 글쇠로 옮기는 중에는 보내지 않는다.
    first.focus()
    page.keyboard.press("ArrowDown")
    expect(page.locator('input[name="customer"][value="C016"]')).to_be_checked()
    expect(locked).to_have_count(0)
    page.locator("label.ax-opt", has=first).click()  # 누르면 바로
    expect(locked).to_be_visible()
