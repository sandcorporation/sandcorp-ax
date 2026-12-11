"""흐름 설정 Slack 칸 e2e: 키보드만으로 채널 저장·연결 끊기 창, 390px 가로 스크롤 없음(#78).
동작 뒤 초점은 쪽 맨 앞이 아니라 Slack 칸으로 돌아온다(#120)."""

from __future__ import annotations

from collections.abc import Generator

import pytest
from playwright.sync_api import Page, expect
from pytest_django.live_server_helper import LiveServer

from accounts.testing import Seat, seat
from intake import slack_link
from intake.tests.slack_fake import FakeSlack

pytestmark = [pytest.mark.e2e, pytest.mark.timeout(3, func_only=True)]


@pytest.fixture
def admin(transactional_db: None) -> Generator[Seat]:
    old = slack_link.use(FakeSlack())
    yield seat("alpha", role="admin")
    slack_link.use(old)


def test_keyboard_only_channels_at_390px(page: Page, live_server: LiveServer, admin: Seat) -> None:
    page.context.add_cookies(
        [{"name": "sessionid", "value": admin.client.cookies["sessionid"].value,
          "url": live_server.url}]
    )  # fmt: skip
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto(admin.url("settings/flow/"))
    page.wait_for_load_state("load")
    wide = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
    assert wide <= 0, f"가로 스크롤 {wide}px"

    form = page.get_by_role("form", name="알림 채널")
    work = form.get_by_role("combobox", name="업무 채널")
    work.focus()
    work.select_option("C1")  # 키보드 화살표와 같은 change
    page.keyboard.press("Tab")
    expect(form.get_by_role("combobox", name="관리자 채널")).to_be_focused()
    page.keyboard.press("Tab")
    expect(form.get_by_role("button", name="저장")).to_be_focused()
    page.keyboard.press("Enter")
    expect(page.locator(".sc-savebar-text")).to_have_text("채널을 저장했습니다")
    expect(page.get_by_role("heading", name="Slack", exact=True)).to_be_focused()
    expect(page.get_by_role("combobox", name="업무 채널")).to_have_value("C1")

    page.get_by_role("button", name="연결 끊기").focus()
    page.keyboard.press("Enter")
    dialog = page.get_by_role("dialog", name="Slack 연결을 끊을까요?")
    expect(dialog).to_be_visible()
    expect(dialog.get_by_role("button", name="취소")).to_be_focused()
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()


def test_keyboard_focus_returns_to_slack_panel(
    page: Page, live_server: LiveServer, admin: Seat
) -> None:
    page.context.add_cookies(
        [{"name": "sessionid", "value": admin.client.cookies["sessionid"].value,
          "url": live_server.url}]
    )  # fmt: skip
    page.goto(admin.url("settings/flow/"))
    page.get_by_role("button", name="채널 목록 다시 읽기").focus()
    page.keyboard.press("Enter")
    expect(page.locator(".sc-savebar-text")).to_contain_text("채널 목록을 다시 읽었습니다")
    expect(page.get_by_role("combobox", name="업무 채널")).to_be_focused()

    page.get_by_role("button", name="연결 끊기").focus()
    page.keyboard.press("Enter")
    dialog = page.get_by_role("dialog", name="Slack 연결을 끊을까요?")
    dialog.get_by_role("button", name="취소").press("Tab")
    expect(dialog.get_by_role("button", name="연결 끊기")).to_be_focused()
    page.keyboard.press("Enter")
    expect(page.locator(".sc-savebar-text")).to_contain_text("Slack 연결을 끊었습니다")
    expect(page.get_by_role("heading", name="Slack", exact=True)).to_be_focused()
