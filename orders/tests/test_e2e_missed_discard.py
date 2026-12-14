"""거래처 칸에서 버려 묶음이 끝날 때(#460): 남은 줄을 보고 키보드로 버린다."""

from __future__ import annotations

import pytest
from playwright.sync_api import Page, Request, expect
from pytest_django.live_server_helper import LiveServer

from accounts.testing import seat
from orders.tests.test_confirm_box import _load
from orders.tests.test_e2e_stale_card import _open
from orders.tests.test_missed_discard import TEXT, _new_customer

pytestmark = [pytest.mark.e2e, pytest.mark.timeout(3, func_only=True)]


def test_the_lines_of_every_ending_paste_are_seen_before_discarding(
    page: Page, live_server: LiveServer, transactional_db: None
) -> None:
    who = seat("alpha")
    _load(who)
    (first, _second) = _new_customer(who, TEXT, TEXT.replace("석회", "비료"))
    page.set_viewport_size({"width": 390, "height": 844})
    _open(page, live_server, who, first)
    sent: list[Request] = []
    page.on("request", lambda r: sent.append(r) if r.method == "POST" else None)
    panel = page.locator("form.ax-cust")
    discard = panel.get_by_role("button", name="묶인 주문까지 버리기")
    seen = panel.get_by_role("checkbox", name="남은 줄 확인함")

    panel.locator("summary", has_text="버리기").press("Enter")
    discard.press("Enter")
    expect(panel.get_by_role("alert")).to_have_text("남은 줄을 확인해 주세요.")
    expect(seen).to_be_focused()
    lines = panel.get_by_role("group", name="빠진 건일 수 있는 줄")
    expect(lines).to_contain_text("석회 두포")
    expect(lines).to_contain_text("비료 두포")

    seen.press("Enter")  # 아무것도 보내지 않는다 — 첫 단추는 장부 쪽이다
    seen.press("Space")
    discard.press("Enter")
    expect(page.get_by_text("새 거래처와 묶인 주문을 버렸습니다.")).to_be_visible()
    assert len(sent) == 2
