"""저장하지 않고 다녀와도 날짜·곳 물음의 답과 「품목일 수 있음」 알림이 맞게 남는다(#428, #422)."""

from __future__ import annotations

import pytest
from playwright.sync_api import Page, expect
from pytest_django.live_server_helper import LiveServer

from accounts.testing import Seat, seat
from intake.models import Message
from orders.tests.test_customers import HEAD, _card, _load, _paste
from orders.tests.test_e2e_stale_card import _open
from orders.tests.test_stale_card import _press

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.timeout(3, func_only=True),
    pytest.mark.usefixtures("recorded_drafts"),
]

ASKED = HEAD + (
    "[들녘농원] [오전 9:00] 상토 10포 2층, 3층 내일 아니면 모레 아니면 12월 초\n장갑 필요"
)
WARNING = "날짜를 확인하세요"
NOTICE = "품목일 수 있음: 장갑"


def _leave_and_return(page: Page, who: Seat, m: Message) -> None:
    page.goto(who.url("prices/"))
    page.goto(who.url(f"?m={m.pk}"))


@pytest.mark.parametrize("width", [1280, 390])
def test_asked_answers_and_the_notice_stay_after_leaving(
    page: Page, live_server: LiveServer, transactional_db: None, width: int
) -> None:
    who = seat("alpha")
    _load(who)
    (m,) = _paste(who, ASKED)
    page.set_viewport_size({"width": width, "height": 844})
    _open(page, live_server, who, m)
    page.locator('input[name="ask-date"]').first.check()
    page.locator('input[name="ask-places"][value="each"]').check()

    _leave_and_return(page, who, m)

    expect(page.locator('input[name="ask-date"]').first).to_be_checked()
    expect(page.locator('input[name="ask-places"][value="each"]')).to_be_checked()
    expect(page.locator('input[name="delivery_date"]')).not_to_have_value("")
    expect(page.get_by_text(WARNING)).to_be_hidden()
    expect(page.get_by_text(NOTICE).first).to_be_visible()


def test_a_cleared_saved_date_still_warns_after_leaving(
    page: Page, live_server: LiveServer, transactional_db: None
) -> None:
    who = seat("alpha")
    _load(who)
    (m,) = _paste(who, ASKED)
    day = {"ask-date": "2026-04-15", "delivery_date": "2026-04-15"}
    assert _press(who, m, _card(who, m) | day, "hold").status_code == 303
    _open(page, live_server, who, m)
    date = page.locator('input[name="delivery_date"]')
    date.fill("")
    expect(page.get_by_text(WARNING)).to_be_visible()

    _leave_and_return(page, who, m)

    expect(date).to_have_value("")
    expect(page.get_by_text(WARNING)).to_be_visible()
