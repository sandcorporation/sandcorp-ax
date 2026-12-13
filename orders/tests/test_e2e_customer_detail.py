"""거래처 상세 e2e: 390px 에서 주문 카드의 「<이름> 거래처 보기」 → 상세 → 그 건이 보이고
옆으로 넘치지 않는다. 상세의 넘길 일은 목록의 그 줄로 간다."""

from __future__ import annotations

from collections.abc import Generator

import pytest
from playwright.sync_api import Page, expect
from pytest_django.live_server_helper import LiveServer
from sandcorp_kit.core.context import with_tenant

from accounts.testing import Seat, seat
from intake.models import Handoff, Message
from orders.tests.test_customer_code import _order
from orders.tests.test_customers import _load, _paste

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.timeout(3, func_only=True),
    pytest.mark.usefixtures("recorded_drafts"),
]


@pytest.fixture
def received(transactional_db: None) -> Generator[tuple[Seat, Message]]:
    who = seat("alpha")
    _load(who)
    (m,) = _paste(who, _order("선우길"))
    yield who, m


def test_card_link_opens_the_customer_with_this_case(
    page: Page, live_server: LiveServer, received: tuple[Seat, Message]
) -> None:
    who, m = received
    page.set_viewport_size({"width": 390, "height": 844})
    page.context.add_cookies(
        [{"name": "sessionid", "value": who.client.cookies["sessionid"].value,
          "url": live_server.url}]
    )  # fmt: skip
    page.goto(who.url(f"?m={m.pk}"))
    link = page.get_by_role("link", name="선우길 C007 거래처 보기")
    expect(link).to_have_text("선우길 거래처 보기")
    box = link.bounding_box()
    assert box is not None and box["height"] >= 44
    link.click()
    expect(page.get_by_role("heading", level=1)).to_have_text("선우길 C007")
    cases = page.get_by_role("list", name="최근 건")
    expect(cases.get_by_role("listitem")).to_have_count(1)
    expect(cases).to_contain_text("상토 3포")
    assert page.evaluate("document.documentElement.scrollWidth") <= 390
    expect(cases.get_by_role("link")).to_have_attribute(
        "href", who.url(f"w/orders/?m={m.pk}&from=list")
    )


def test_handoff_link_lands_on_its_row(
    page: Page, live_server: LiveServer, received: tuple[Seat, Message]
) -> None:
    who, m = received
    with with_tenant(who.tenant):
        h = Handoff.objects.create(
            message=m, to=Handoff.HELD, customer="선우길", customer_code="C007",
            text="상토", reason="재고 확인",
        )  # fmt: skip
    page.set_viewport_size({"width": 390, "height": 844})
    page.context.add_cookies(
        [{"name": "sessionid", "value": who.client.cookies["sessionid"].value,
          "url": live_server.url}]
    )  # fmt: skip
    page.goto(who.url("customers/C007/"))
    page.get_by_role("link", name="재고 확인").click()
    row = page.locator(f"li#h-{h.pk}")
    expect(row).to_be_focused()
    expect(row).to_be_in_viewport()
    box = row.get_by_role("link", name="선우길 C007 거래처 보기").bounding_box()
    assert box is not None and box["height"] >= 44 and box["width"] >= 44
