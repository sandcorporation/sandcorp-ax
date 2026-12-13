"""쓰기 대기 내려받기·여럿 닫기 브라우저 시험: 키보드만으로, 좁은 화면."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest
from playwright.sync_api import Page, expect
from pytest_django.live_server_helper import LiveServer
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant

from accounts.testing import Seat
from intake.tests.test_ledger_copy import FARM_BOOK, FARM_MAP, T0
from orders import prices
from orders.tests.test_export import _filed, _order

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.timeout(3, func_only=True),
    pytest.mark.usefixtures("recorded_drafts"),
]


@pytest.fixture
def waiting(transactional_db: None) -> Seat:
    """확인한 주문 하나와 단가 일감 하나가 엑셀을 기다리는 테넌트."""
    admin = _filed(FARM_BOOK, FARM_MAP)
    _order(admin, "[박말순] [오전 9:00] 고토 6포")
    with with_tenant(admin.tenant), use_clock(FixedClock(T0 + timedelta(minutes=1))):
        prices.set_price("XL1", 13000)
    return admin


def test_download_then_close_by_keyboard_on_a_narrow_screen(
    page: Page, live_server: LiveServer, waiting: Seat, tmp_path: Path
) -> None:
    page.set_viewport_size({"width": 390, "height": 844})
    page.context.add_cookies(
        [{"name": "sessionid", "value": waiting.client.cookies["sessionid"].value,
          "url": live_server.url}]
    )  # fmt: skip
    page.goto(live_server.url + waiting.url("writes/"))

    page.get_by_role("link", name="엑셀로 내려받기").focus()
    with page.expect_download() as download:
        page.keyboard.press("Enter")
    assert download.value.suggested_filename.endswith(".xlsx")

    page.get_by_role("link", name="직접 넣음 여럿 닫기").focus()
    page.keyboard.press("Enter")
    dialog = page.get_by_role("alertdialog")
    expect(dialog.get_by_role("link", name="그만두기")).to_be_focused()
    expect(dialog.get_by_role("checkbox")).to_have_count(2)
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    page.screenshot(path=tmp_path / "close.png", full_page=True)
    page.keyboard.press("Shift+Tab")
    expect(dialog.get_by_role("button", name="닫기")).to_be_focused()
    page.keyboard.press("Enter")

    expect(page.get_by_role("status").filter(has_text="2건 직접 넣음으로 닫음")).to_be_visible()
    expect(page.get_by_role("link", name="엑셀로 내려받기")).to_have_count(0)
