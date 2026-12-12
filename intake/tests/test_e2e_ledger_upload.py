"""장부 파일 올리기 브라우저 시험: 키보드로 올리기, 좁은 화면, 고른 맞춤 두기."""

from __future__ import annotations

from pathlib import Path

import pytest
from playwright.sync_api import Page, expect
from pytest_django.live_server_helper import LiveServer
from sandcorp_kit.core.context import with_tenant

from accounts.testing import seat
from connector import headers
from intake.tests.test_ledger_upload import send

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


def test_choices_not_yet_confirmed_survive_another_upload(
    page: Page, live_server: LiveServer, transactional_db: None, tmp_path: Path
) -> None:
    who = seat("alpha", role="admin")
    send(who, "거래처.csv", "업체코드,상호\n1001,문구점\n".encode())
    prices = tmp_path / "단가표.csv"
    prices.write_text("품번,품명\n2001,볼펜\n", encoding="utf-8")
    page.context.add_cookies(
        [{"name": "sessionid", "value": who.client.cookies["sessionid"].value,
          "url": live_server.url}]
    )  # fmt: skip
    page.goto(live_server.url + who.url("settings/ledger-map/"))
    page.get_by_label("종류").select_option("customers")
    page.get_by_label("코드 열").select_option("A")
    page.get_by_label("상호 앱 칸").select_option("name")

    page.get_by_label("장부 파일").set_input_files(prices)
    page.get_by_role("button", name="올리기").click()

    expect(page.get_by_role("heading", name="단가표", exact=True)).to_be_visible()
    first = page.get_by_role("region", name="거래처")
    expect(first.get_by_label("종류")).to_have_value("customers")
    expect(first.get_by_label("코드 열")).to_have_value("A")
    expect(first.get_by_label("상호 앱 칸")).to_have_value("name")


def test_refresh_buttons_keep_choices_not_yet_confirmed(
    page: Page, live_server: LiveServer, transactional_db: None
) -> None:
    who = seat("alpha", role="admin")
    send(who, "거래처.csv", "업체코드,상호\n1001,문구점\n".encode())
    with with_tenant(who.tenant):
        headers.request()  # 읽기가 대기 중이라 「다시 보기」가 보인다
    page.context.add_cookies(
        [{"name": "sessionid", "value": who.client.cookies["sessionid"].value,
          "url": live_server.url}]
    )  # fmt: skip
    page.goto(live_server.url + who.url("settings/ledger-map/"))
    page.get_by_label("종류").select_option("customers")
    page.get_by_label("코드 열").select_option("A")
    page.get_by_label("상호 앱 칸").select_option("name")

    with page.expect_navigation():
        page.get_by_role("button", name="다시 보기").click()

    expect(page.get_by_label("종류")).to_have_value("customers")
    expect(page.get_by_label("코드 열")).to_have_value("A")
    expect(page.get_by_label("상호 앱 칸")).to_have_value("name")
