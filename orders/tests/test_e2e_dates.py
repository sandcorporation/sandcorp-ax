"""배송일이 둘인 글은 화면에서 하나를 고르면 날짜 칸이 차고 확인된다(#303)."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
from playwright.sync_api import Page, expect
from pytest_django.live_server_helper import LiveServer
from sandcorp_kit.core.clock import FixedClock, use_clock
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


@pytest.fixture(autouse=True)
def on_the_recorded_day() -> Iterator[None]:
    """녹화한 초안은 그 날 밖에서 읽으면 날짜가 밀린다."""
    with use_clock(FixedClock(datetime(2026, 12, 14, 3, 0, tzinfo=UTC))):
        yield


@pytest.mark.parametrize("width", [1280, 390])
def test_picking_a_day_fills_the_date_and_confirms(
    page: Page, live_server: LiveServer, transactional_db: None, width: int
) -> None:
    who = seat("alpha")
    _load(who)
    (m,) = _paste(who, HEAD + "[박말순] [오전 9:00] 상토 10포 내일 아니면 모레 아니면 12월 초")
    page.set_viewport_size({"width": width, "height": 800})
    _open(page, live_server, who, m)
    date = page.get_by_label("배송일", exact=True)
    expect(date).to_have_value("")
    warning = page.get_by_text("「12월 초」 — 날짜를 확인하세요")
    expect(warning).to_be_visible()

    page.get_by_role("radio", name="4/16(목) 「모레」").check()
    expect(date).to_have_value("2026-04-16")
    expect(warning).to_be_hidden()
    # 날짜 칸을 고치면 고른 표시가 따라간다
    date.fill("2026-04-20")
    expect(page.get_by_role("radio", name="4/16(목) 「모레」")).not_to_be_checked()
    page.get_by_role("radio", name="4/15(수) 「내일」").check()
    page.locator('button[value="confirm"]').click()

    expect(page.get_by_text("확인했습니다")).to_be_visible()
    with with_tenant(who.tenant):
        [line] = OrderLine.objects.all()
    assert str(line.delivery_on) == "2026-04-15"
