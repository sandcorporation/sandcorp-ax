"""장부 파일 올리기 브라우저 시험: 키보드로 올리기, 좁은 화면."""

from __future__ import annotations

from pathlib import Path

import pytest
from playwright.sync_api import Page, expect
from pytest_django.live_server_helper import LiveServer

from accounts.testing import seat

pytestmark = [pytest.mark.e2e, pytest.mark.timeout(3, func_only=True)]


def test_upload_by_keyboard_on_a_narrow_screen(
    page: Page, live_server: LiveServer, transactional_db: None, tmp_path: Path
) -> None:
    who = seat("alpha", role="admin")
    csv = tmp_path / "품목.csv"
    csv.write_text("품번,품명,납품가\n2001,볼펜,300\n", encoding="utf-8")
    page.set_viewport_size({"width": 390, "height": 844})
    page.context.add_cookies(
        [{"name": "sessionid", "value": who.client.cookies["sessionid"].value,
          "url": live_server.url}]
    )  # fmt: skip
    page.goto(live_server.url + who.url("settings/ledger-map/"))

    picker = page.get_by_label("장부 파일")
    picker.focus()
    with page.expect_file_chooser() as chooser:
        page.keyboard.press("Enter")
    chooser.value.set_files(csv)
    page.keyboard.press("Tab")
    button = page.get_by_role("button", name="올리기")
    expect(button).to_be_focused()
    page.keyboard.press("Enter")

    expect(page.get_by_role("heading", name="품목", exact=True)).to_be_visible()
    expect(page.get_by_role("status").filter(has_text="품목.csv 읽음")).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
