"""주문 확인 단추가 밀리거나 가려지지 않는다(#299·#300·#301) — 1280·1366 마우스, 390px 터치."""

import re

import pytest
from playwright.sync_api import Browser, Locator, Page, expect
from pytest_django.live_server_helper import LiveServer

from accounts.testing import Seat
from conftest import PAGE_WAIT_MS, _new_context
from orders.tests.test_e2e_inbox import BATCH, _login, staff

__all__ = ["staff"]

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.timeout(3, func_only=True),
    pytest.mark.usefixtures("recorded_drafts"),
]


def _box(target: Locator) -> tuple[float, float, float, float]:
    b = target.bounding_box()
    assert b is not None
    return b["x"], b["y"], b["width"], b["height"]


def _overlap(a: Locator, b: Locator) -> bool:
    ax, ay, aw, ah = _box(a)
    bx, by, bw, bh = _box(b)
    return ax < bx + bw and bx < ax + aw and ay < by + bh and by < ay + ah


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


@pytest.mark.parametrize(("width", "height"), [(1280, 600), (390, 640)])
def test_toast_stays_off_the_action_row_and_closes(
    page: Page, live_server: LiveServer, staff: Seat, width: int, height: int
) -> None:
    _open(page, live_server, staff, width, height)
    toast = page.locator("[data-toast]")
    actions = page.locator(".ax-detail .ax-actions")
    expect(toast).to_be_visible()
    assert not _overlap(toast, actions)
    close = toast.get_by_role("button", name="알림 닫기")
    close.focus()
    page.keyboard.press("Enter")
    expect(toast).to_have_count(0)
    expect(page.get_by_role("main")).to_be_focused()


def test_save_error_is_above_the_sticky_rows_at_390px(
    page: Page, live_server: LiveServer, staff: Seat
) -> None:
    _open(page, live_server, staff, 390, 640)
    page.get_by_label(re.compile("^수량")).fill("")
    page.get_by_role("button", name="확인", exact=True).click()
    error = page.locator("#save-e")
    expect(error).to_be_focused()
    # 오류 글이 화면 맨 아래(붙박이 줄 뒤)에 놓이는 높이에서 초점이 다시 가도 줄 위로 올라온다.
    top = error.evaluate("e => e.getBoundingClientRect().top + scrollY")
    page.set_viewport_size({"width": 390, "height": int(top + _box(error)[3]) + 8})
    error.evaluate("e => { e.blur(); scrollTo(0, 0); e.focus(); }")
    y, h = _box(error)[1], _box(error)[3]
    actions = _box(page.locator(".ax-detail .ax-actions"))[1]
    assert y >= 0 and y + h <= actions, (y, h, actions)


def test_touch_at_390px_closes_the_toast_and_confirms_with_one_tap(
    browser: Browser, live_server: LiveServer, staff: Seat
) -> None:
    context = _new_context(browser, live_server.url, touch=True)
    try:
        page = context.new_page()
        page.set_default_timeout(PAGE_WAIT_MS)
        _open(page, live_server, staff, 390, 844)
        page.get_by_role("button", name="알림 닫기").tap()
        expect(page.locator("[data-toast]")).to_have_count(0)
        page.get_by_label("비고").tap()
        page.get_by_role("button", name="확인", exact=True).tap()
        expect(page.locator("[data-toast]")).to_contain_text("확인")
    finally:
        context.tracing.stop()
        context.close()


def test_a_guessed_delivery_date_does_not_follow_to_a_change(
    page: Page, live_server: LiveServer, staff: Seat
) -> None:
    _open(page, live_server, staff, 1280, 720)
    delivery, kind = page.get_by_label("배송일"), page.get_by_label("처리")
    expect(delivery).not_to_have_value("")
    guessed = delivery.input_value()

    kind.select_option("change")
    expect(delivery).to_have_value("")
    kind.select_option("order")
    expect(delivery).to_have_value(guessed)
