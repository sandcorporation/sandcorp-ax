"""메일 연결 화면 e2e: 키보드만으로 연결 끊기 확인 창, 390px 주소 줄바꿈, 돌아온 결과 초점(#103)."""

from __future__ import annotations

from collections.abc import Generator

import pytest
from playwright.sync_api import Page, expect
from pytest_django.live_server_helper import LiveServer

from accounts.testing import Seat, seat
from intake import mailbox_link
from intake.mailbox_link import Outcome
from intake.tests.mailbox_fake import FakeMailbox, gmail, outlook

pytestmark = [pytest.mark.e2e, pytest.mark.timeout(3, func_only=True)]

LONG = "customer-support.inquiries-and-orders@hanbit-trading-company.example.com"


@pytest.fixture
def box() -> Generator[FakeMailbox]:
    fake = FakeMailbox()
    fake.add("alpha", outlook(address=LONG, state="needs_reconnect", reason="invalid_grant"))
    fake.add("alpha", gmail())
    old = mailbox_link.use(fake)
    yield fake
    mailbox_link.use(old)


@pytest.fixture
def admin(transactional_db: None) -> Seat:
    return seat("alpha", role="admin")


def test_keyboard_disconnect_at_390px(
    page: Page, live_server: LiveServer, admin: Seat, box: FakeMailbox
) -> None:
    page.context.add_cookies(
        [{"name": "sessionid", "value": admin.client.cookies["sessionid"].value,
          "url": live_server.url}]
    )  # fmt: skip
    page.set_viewport_size({"width": 390, "height": 844})
    consent = "https://login.example.test/adminconsent?client_id=x"
    box.next = Outcome("failed", failure="admin_consent_required", consent_url=consent)
    page.goto(admin.url("settings/mailbox/"))
    expect(page.get_by_role("heading", name="연결 2")).to_be_focused()
    expect(page.get_by_role("alert").first).to_contain_text("회사 관리자 승인이 필요합니다")
    wide = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
    assert wide <= 0, f"가로 스크롤 {wide}px"

    page.get_by_role("button", name="관리자 동의 주소 복사").focus()
    page.keyboard.press("Enter")
    expect(page.locator("[data-say]")).to_have_text("복사했습니다")

    page.get_by_role("button", name=f"{LONG} 다시 연결").focus()
    page.keyboard.press("Tab")
    cut = page.get_by_role("button", name=f"{LONG} 연결 끊기")
    expect(cut).to_be_focused()
    page.keyboard.press("Enter")
    dialog = page.get_by_role("dialog", name=f"{LONG} 연결을 끊을까요?")
    expect(dialog).to_be_visible()
    expect(dialog.get_by_role("button", name="취소")).to_be_focused()
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()

    cut.focus()
    page.keyboard.press("Enter")
    page.keyboard.press("Tab")
    expect(dialog.get_by_role("button", name="연결 끊기")).to_be_focused()
    page.keyboard.press("Enter")
    expect(page.locator("[data-say]")).to_have_text(f"연결을 끊었습니다: {LONG}.")
    expect(page.get_by_role("heading", name="연결 1")).to_be_focused()
    assert box.disconnected == ["c1"]
