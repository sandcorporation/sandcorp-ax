"""곳이 셋인 주문은 「곳마다」를 고르면 확인되고 장부에 곱한 수가 들어간다(#357)."""

from __future__ import annotations

import pytest
from playwright.sync_api import Page, expect
from pytest_django.live_server_helper import LiveServer
from sandcorp_kit.core.context import with_tenant

from accounts.testing import seat
from orders.models import OrderLine
from orders.tests.test_customers import HEAD, _load, _paste
from orders.tests.test_e2e_stale_card import _open

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.timeout(3, func_only=True),
    pytest.mark.usefixtures("recorded_drafts"),
]


@pytest.mark.parametrize("width", [1280, 390])
def test_picking_each_place_confirms_the_multiplied_quantity(
    page: Page, live_server: LiveServer, transactional_db: None, width: int
) -> None:
    who = seat("alpha")
    _load(who)
    text = "[박말순] [오전 9:00] 상토 10포 2층 회의실, 3층 로비, 5층 탕비실"
    (m,) = _paste(who, HEAD + text)
    page.set_viewport_size({"width": width, "height": 800})
    _open(page, live_server, who, m)
    each = page.get_by_role("radio", name="곳마다 이 수량")
    expect(page.get_by_text("3곳: 2층 회의실 · 3층 로비 · 5층 탕비실")).to_be_visible()

    # 처리를 「주문 아님」으로 바꾸면 물음도 접힌다
    kind = page.get_by_label("처리")
    kind.select_option("other")
    expect(each).to_be_hidden()
    kind.select_option("order")
    each.check()
    page.locator('button[value="confirm"]').click()

    expect(page.get_by_text("확인했습니다")).to_be_visible()
    with with_tenant(who.tenant):
        [line] = OrderLine.objects.all()
    assert line.qty == 30
