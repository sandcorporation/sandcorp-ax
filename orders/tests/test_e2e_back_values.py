"""뒤로 가기가 다른 줄의 값을 되살리지 않는다(#390). 이미 확인한 건의 [확인]은 알린다(#392)."""

from __future__ import annotations

import pytest
from playwright.sync_api import Page, expect
from pytest_django.live_server_helper import LiveServer
from sandcorp_kit.core.context import with_tenant

from accounts.testing import seat
from orders.models import OrderLine
from orders.tests.test_customers import PHONED, _card, _confirm, _fresh, _load, _paste, _step
from orders.tests.test_e2e_stale_card import _open

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.timeout(3, func_only=True),
    pytest.mark.usefixtures("recorded_drafts"),
]


def test_back_after_a_price_keeps_the_next_line_at_its_own_price(
    page: Page, live_server: LiveServer, transactional_db: None
) -> None:
    who = seat("alpha")
    _load(who)
    (m,) = _paste(who, PHONED + "\n석회고토 3포")
    assert _step(who, m, "same", candidate="C007", **_card(who, m)).status_code == 303
    assert _confirm(who, _fresh(who, m)).status_code == 303
    _open(page, live_server, who, m)
    page.goto(who.url("prices/"))
    prices = page.locator("input[name=price]")
    expect(prices).to_have_count(2)
    next_price = prices.nth(1).input_value()
    prices.first.fill("999999")
    page.get_by_role("button", name="단가 넣기").first.click()
    expect(prices).to_have_count(1)

    page.go_back()

    expect(prices).to_have_count(1)
    expect(prices).to_have_value(next_price)


def test_confirm_on_a_tab_left_open_after_confirming_says_so(
    page: Page, live_server: LiveServer, transactional_db: None
) -> None:
    who = seat("alpha")
    _load(who)
    (m,) = _paste(who, PHONED)
    assert _step(who, m, "same", candidate="C007", **_card(who, m)).status_code == 303
    _open(page, live_server, who, m)
    page.get_by_label("수량").fill("77")
    assert _confirm(who, _fresh(who, m)).status_code == 303  # 다른 사람이 먼저

    page.locator('button[value="confirm"]').click()

    expect(page.get_by_text("이미 확인한 건이라")).to_be_visible()
    expect(page.get_by_role("heading", level=1)).to_contain_text("1번")
    with with_tenant(who.tenant):
        [line] = OrderLine.objects.all()
    assert int(line.qty) == 10
