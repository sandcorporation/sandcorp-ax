"""모르는 이름이 섞인 글은 안내를 보고 고르고, 세 손님 세 줄은 3건이 된다(#336)."""

from __future__ import annotations

import pytest
from playwright.sync_api import Page, expect
from pytest_django.live_server_helper import LiveServer
from sandcorp_kit.core.context import with_tenant

from accounts.testing import seat
from orders.models import OrderLine
from orders.tests.test_customers import _load

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.timeout(3, func_only=True),
    pytest.mark.usefixtures("recorded_drafts"),
]


@pytest.mark.parametrize("width", [1280, 390])
def test_rows_split_and_an_unknown_name_asks(
    page: Page, live_server: LiveServer, transactional_db: None, width: int
) -> None:
    who = seat("alpha")
    _load(who)
    session = who.client.cookies["sessionid"].value
    page.context.add_cookies([{"name": "sessionid", "value": session, "url": live_server.url}])
    page.set_viewport_size({"width": width, "height": 800})
    page.goto(who.url())

    page.locator("#paste").fill("박말순 고토 5포\n홍길동 상토 3포")
    page.get_by_role("button", name="건별로 나누기").click()
    guide = page.get_by_text("손님마다 빈 줄로 띄우세요")
    expect(guide).to_be_visible()
    expect(page.get_by_role("group", name="손님 확인 · 박말순, 홍길동")).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth") <= width
    page.get_by_role("radio", name="한 손님 주문").check()
    page.locator('button[value="confirm"]').click()
    expect(page.get_by_text("확인했습니다")).to_be_visible()

    page.locator("#paste").fill("김영수 상토 10포\n박말순 고토 5포\n편옥자 복합비료 3포")
    page.get_by_role("button", name="건별로 나누기").click()
    expect(page.get_by_text("3건으로 나눴습니다.")).to_be_visible()
    with with_tenant(who.tenant):
        assert OrderLine.objects.count() == 2
