"""주문 확인 단추가 밀리거나 가려지지 않는다(#299)."""

import pytest
from playwright.sync_api import Locator, Page, expect
from pytest_django.live_server_helper import LiveServer

from accounts.testing import Seat
from orders.tests.test_e2e_inbox import BATCH, _login, staff

__all__ = ["staff"]

pytestmark = [pytest.mark.e2e, pytest.mark.timeout(3, func_only=True)]


def _box(target: Locator) -> tuple[float, float, float, float]:
    b = target.bounding_box()
    assert b is not None
    return b["x"], b["y"], b["width"], b["height"]


def _open(page: Page, live_server: LiveServer, staff: Seat, width: int, height: int) -> None:
    assert staff.client.post(staff.url(), {"text": BATCH}).status_code == 303
    _login(page, live_server, staff)
    page.set_viewport_size({"width": width, "height": height})
    page.goto(staff.url())  # 「2건으로 나눴습니다」 알림이 함께 뜬다


@pytest.mark.parametrize("width", [1280, 1366])
def test_confirm_does_not_move_while_typing_and_one_click_confirms(
    page: Page, live_server: LiveServer, staff: Seat, width: int
) -> None:
    _open(page, live_server, staff, width, 720)
    confirm = page.get_by_role("button", name="확인", exact=True)
    note = page.get_by_label("비고")
    note.fill("문 앞")
    typing = _box(confirm)
    note.blur()
    assert _box(confirm) == typing
    note.focus()
    x, y, w, h = _box(confirm)
    page.mouse.click(x + w / 2, y + h / 2)
    expect(page.locator("[data-toast]")).to_contain_text("확인")
