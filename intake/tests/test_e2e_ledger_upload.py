"""장부 파일 올리기 브라우저 시험: 키보드로 올리기, 좁은 화면, 고른 맞춤 두기."""

from __future__ import annotations

from pathlib import Path

import pytest
from playwright.sync_api import Locator, Page, expect
from pytest_django.live_server_helper import LiveServer
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import with_tenant

from accounts.testing import seat
from connector import headers
from connector.models import Helper
from connector.testing import bind_all
from intake.tests.test_ledger_upload import send, xlsx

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
        Helper.objects.create(client_id="helper", seen_at=now())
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


def second_upload(
    page: Page, live_server: LiveServer, tmp_path: Path, *, more: tuple[str, ...] = ()
) -> None:
    """칸 많은 거래처를 맞춰 둔 화면에서 단가표(와 `more` 탭)를 고른다. 새 구역은 아래에 생긴다."""
    who = seat("alpha", role="admin")
    bind_all(who.tenant, "customers")  # 맞춘 시트는 칸 줄이 펼쳐진다
    heads = ",".join(f"칸{n}" for n in range(12))
    send(who, "customers.csv", f"{heads}\n".encode())
    tabs = ("단가표", *more)
    book = tmp_path / "새장부.xlsx"
    book.write_bytes(xlsx({tab: [["품번", "품명"], [2001, "볼펜"]] for tab in tabs}))
    page.context.add_cookies(
        [{"name": "sessionid", "value": who.client.cookies["sessionid"].value,
          "url": live_server.url}]
    )  # fmt: skip
    page.goto(live_server.url + who.url("settings/ledger-map/"))
    page.get_by_label("장부 파일").set_input_files(book)


def test_the_notice_leads_to_the_new_section_on_a_narrow_screen(
    page: Page, live_server: LiveServer, transactional_db: None, tmp_path: Path
) -> None:
    page.set_viewport_size({"width": 390, "height": 844})
    # 아래에 구역이 더 있으면 건너뛴 제목이 화면 맨 위, 알림 자리로 올라온다
    second_upload(
        page,
        live_server,
        tmp_path,
        more=("창고별 재고 현황", "출고 월별 집계표", "행사 할인 가격표"),
    )
    page.get_by_role("button", name="올리기").click()

    expect(page.get_by_role("status").filter(has_text="새로 맞출 구역: 단가표")).to_be_visible()
    heading = page.get_by_role("heading", name="단가표", exact=True)
    expect(heading).not_to_be_in_viewport()
    page.get_by_role("link", name="단가표 맞추기").click()

    expect(heading).to_be_focused()
    expect(heading).to_be_in_viewport()
    # 위에 붙은 알림이 제목을 가리지 않는다
    assert heading.evaluate(
        "e => { const r = e.getBoundingClientRect();"
        " return document.elementFromPoint(r.x + 1, r.y + r.height / 2) === e; }"
    )
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


def test_the_new_section_is_reached_by_keyboard(
    page: Page, live_server: LiveServer, transactional_db: None, tmp_path: Path
) -> None:
    second_upload(page, live_server, tmp_path)
    page.get_by_role("button", name="올리기").press("Enter")

    said = page.get_by_role("status").filter(has_text="새로 맞출 구역: 단가표")
    expect(said).to_be_focused()
    page.keyboard.press("Tab")
    expect(page.get_by_role("link", name="단가표 맞추기")).to_be_focused()
    page.keyboard.press("Enter")

    expect(page.get_by_role("heading", name="단가표", exact=True)).to_be_focused()
    page.keyboard.press("Tab")
    expect(page.get_by_role("region", name="단가표").get_by_label("종류")).to_be_focused()


def settle(page: Page) -> None:
    """주소 조각의 초점은 쪽을 다 읽고 처음 그릴 때 온다 — 그 뒤를 본다."""
    page.wait_for_load_state()
    page.evaluate("new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")


def followed_the_link(page: Page, live_server: LiveServer) -> Locator:
    """올린 뒤 알림의 링크로 단가표 구역에 가서 품목 이름 열까지 고른다."""
    who = seat("alpha", role="admin")
    bind_all(who.tenant, "customers")  # 앞 구역이 펼쳐져 오류 상자와 새 구역이 멀어진다
    send(who, "customers.csv", b"a,b,c,d,e\n")
    send(who, "단가표.csv", "품번,품명,단위\n2001,볼펜,EA\n".encode())
    page.context.add_cookies(
        [{"name": "sessionid", "value": who.client.cookies["sessionid"].value,
          "url": live_server.url}]
    )  # fmt: skip
    page.goto(live_server.url + who.url("settings/ledger-map/"))
    page.get_by_role("link", name="단가표 맞추기").click()
    expect(page.get_by_role("heading", name="단가표", exact=True)).to_be_focused()
    section = page.get_by_role("region", name="단가표")
    section.get_by_label("종류").select_option("products")
    section.get_by_label("코드 열").select_option("A")
    section.get_by_label("품명 앱 칸").select_option("name")
    return section


def test_a_failed_confirm_after_the_link_shows_the_error_on_a_narrow_screen(
    page: Page, live_server: LiveServer, transactional_db: None
) -> None:
    page.set_viewport_size({"width": 390, "height": 844})
    followed_the_link(page, live_server)
    page.get_by_role("button", name="확인", exact=True).click()

    error = page.get_by_role("alert").filter(has_text="필수 앱 칸 「단위」")
    expect(error).to_be_visible()
    settle(page)
    expect(error).to_be_focused()
    expect(error).to_be_in_viewport()


def test_a_confirm_by_keyboard_after_the_link_reads_the_result(
    page: Page, live_server: LiveServer, transactional_db: None
) -> None:
    section = followed_the_link(page, live_server)
    section.get_by_label("단위 앱 칸").select_option("unit")
    page.get_by_role("button", name="확인", exact=True).press("Enter")

    said = page.get_by_role("status").filter(has_text="확인됨")
    expect(said).to_be_visible()
    settle(page)
    expect(said).to_be_focused()
    expect(said).to_be_in_viewport()
