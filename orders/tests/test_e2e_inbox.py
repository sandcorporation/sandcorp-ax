"""확인함 e2e: 키보드만으로 붙여넣기 → Enter 확인, 390px 가로 스크롤 없음, 낭독기 이름."""

import json
import re
from pathlib import Path

import pytest
from playwright.sync_api import Page, expect
from pytest_django.live_server_helper import LiveServer
from sandcorp_kit.core.context import with_tenant

from accounts.testing import Seat, seat
from connector import snapshots
from orders import reference

pytestmark = [pytest.mark.e2e, pytest.mark.timeout(3, func_only=True)]

DATA = Path(__file__).parent / "data" / "reference.json"
BATCH = "[선우길] [오전 5:50] 상토 삼십포\n[반영순] [오전 7:02] 진딧물약 세병 오늘 꼭"


@pytest.fixture
def staff(transactional_db: None) -> Seat:
    s = seat("alpha", role="staff")
    with with_tenant(s.tenant):
        reference.replace(json.loads(DATA.read_text()))
    return s


def _no_side_scroll(page: Page) -> None:
    wide = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
    assert wide <= 0, f"가로 스크롤 {wide}px"


def test_keyboard_only_paste_and_confirm_at_390px(
    page: Page, live_server: LiveServer, staff: Seat
) -> None:
    page.context.add_cookies(
        [{"name": "sessionid", "value": staff.client.cookies["sessionid"].value,
          "url": live_server.url}]
    )  # fmt: skip
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto(staff.url())
    _no_side_scroll(page)

    expect(page.get_by_role("button", name="올리기")).to_be_focused()
    page.keyboard.press("Shift+Tab")
    expect(page.get_by_role("textbox", name="받은 글")).to_be_focused()
    page.keyboard.insert_text(BATCH)
    page.keyboard.press("Tab")
    page.keyboard.press("Enter")

    first = page.get_by_role("article", name="선우길 · 새 주문")
    expect(first.get_by_role("blockquote")).to_have_accessible_name("원문")
    expect(first.get_by_role("form", name="초안")).to_be_visible()
    expect(first.get_by_role("combobox", name="거래처")).to_have_value("C007")
    expect(first.get_by_role("combobox", name="품목")).to_have_value("M05")
    expect(first.get_by_role("textbox", name="수량")).to_have_value("30")
    _no_side_scroll(page)

    expect(first.get_by_role("button", name="확인")).to_be_focused()
    page.keyboard.press("Enter")
    second = page.get_by_role("article", name="반영순 · 새 주문")
    expect(second.get_by_role("button", name="확인")).to_be_focused()
    page.keyboard.press("Enter")

    expect(page.get_by_text("확인할 글이 없습니다.")).to_be_visible()
    expect(page.get_by_role("listitem").filter(has_text="진딧물약 세병").first).to_be_visible()
    _no_side_scroll(page)


def test_keyboard_only_hold_drop_restore(page: Page, live_server: LiveServer, staff: Seat) -> None:
    page.context.add_cookies(
        [{"name": "sessionid", "value": staff.client.cookies["sessionid"].value,
          "url": live_server.url}]
    )  # fmt: skip
    staff.client.post(staff.url(), {"text": BATCH})
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto(staff.url())

    first = page.get_by_role("article", name="선우길 · 새 주문")
    expect(first.get_by_role("button", name="확인")).to_be_focused()
    page.keyboard.press("Tab")
    expect(first.get_by_role("button", name="보류")).to_be_focused()
    page.keyboard.press("Enter")
    expect(first.get_by_text("보류", exact=True)).to_be_visible()

    expect(first.get_by_role("button", name="확인")).to_be_focused()
    page.keyboard.press("Tab")
    expect(first.get_by_role("button", name="버리기")).to_be_focused()
    page.keyboard.press("Enter")
    expect(page.get_by_role("article", name="선우길 · 새 주문")).to_have_count(0)

    batch = page.get_by_role("region", name="묶음").first
    batch.get_by_text("버림 1").focus()
    page.keyboard.press("Enter")
    dropped = batch.get_by_role("list", name="버린 건")
    restore = dropped.get_by_role("button", name="선우길 되살리기")
    page.keyboard.press("Tab")
    expect(restore).to_be_focused()
    page.keyboard.press("Enter")
    expect(page.get_by_role("article", name="선우길 · 새 주문")).to_be_visible()
    _no_side_scroll(page)


def test_keyboard_only_manual_excel_close(page: Page, live_server: LiveServer, staff: Seat) -> None:
    assert staff.client.post(staff.url(), {"text": BATCH}).status_code == 303
    page.context.add_cookies(
        [{"name": "sessionid", "value": staff.client.cookies["sessionid"].value,
          "url": live_server.url}]
    )  # fmt: skip
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto(staff.url())
    first = page.get_by_role("article", name="선우길 · 새 주문")
    expect(first.get_by_role("button", name="확인")).to_be_focused()
    page.keyboard.press("Enter")

    open_writes = page.get_by_role("list", name="엑셀에 안 들어간 건")
    item = open_writes.get_by_role("listitem").filter(has_text="상토 삼십포")
    expect(item).to_contain_text("엑셀 대기")
    opener = item.get_by_text("엑셀에 직접 넣음 · 되돌릴 수 없음")  # 누르기 전에 보이는 경고
    expect(opener).to_be_visible()
    sure = item.get_by_role("button", name="선우길 엑셀에 직접 넣음 확인")
    expect(sure).to_be_hidden()  # 한 번 눌러서는 닫히지 않는다 — 확인 단계
    opener.focus()
    page.keyboard.press("Enter")
    expect(sure).to_have_accessible_description(re.compile("되돌릴|다시 보낼 수 없습니다"))
    page.keyboard.press("Tab")
    expect(sure).to_be_focused()
    page.keyboard.press("Enter")
    done = page.get_by_role("listitem").filter(has_text="상토 삼십포")
    expect(done).to_contain_text("엑셀 직접 넣음")
    expect(open_writes).to_have_count(0)
    _no_side_scroll(page)


def test_keyboard_tabs_handoffs_and_prices_at_390px(
    page: Page, live_server: LiveServer, staff: Seat
) -> None:
    page.context.add_cookies(
        [{"name": "sessionid", "value": staff.client.cookies["sessionid"].value,
          "url": live_server.url}]
    )  # fmt: skip
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto(staff.url())
    for name in ("넘길 일", "단가 확인"):
        page.get_by_role("link", name=name).focus()
        page.keyboard.press("Enter")
        expect(page.get_by_role("heading", level=1, name=name)).to_be_visible()
        expect(page.get_by_role("link", name=name)).to_have_attribute("aria-current", "page")
        _no_side_scroll(page)


def test_keyboard_only_round_and_print_at_390px(
    page: Page, live_server: LiveServer, staff: Seat
) -> None:
    row = {
        "received_at": "2026-04-13",
        "customer_code": "C001",
        "customer_name": "박말순",
        "code": "F04",
        "qty": "4",
        "unit": "포",
        "delivery_date": "2026-04-15",
        "seq": "오전",
    }
    with with_tenant(staff.tenant):
        snapshots.receive("orders", "h", [{"row": 2, "id": "XL1", "values": row}])
    page.context.add_cookies(
        [{"name": "sessionid", "value": staff.client.cookies["sessionid"].value,
          "url": live_server.url}]
    )  # fmt: skip
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto(staff.url("dispatch/?day=2026-04-15"))
    expect(page.get_by_role("link", name="배차")).to_have_attribute("aria-current", "page")
    pick = page.get_by_role("combobox", name=re.compile(r"^박말순 석회고토.* 회차$"))
    expect(pick).to_have_value("오전")
    _no_side_scroll(page)
    pick.focus()
    page.keyboard.press("ArrowDown")
    expect(pick).to_have_value("오후")
    page.get_by_role("button", name="오후 배차표 출력").focus()
    page.keyboard.press("Enter")
    expect(page.get_by_role("heading", level=1, name="4/15 오후 배차표")).to_be_visible()
    expect(page.get_by_role("list", name="배차 주문")).to_contain_text("박말순")
    _no_side_scroll(page)


def test_keyboard_report_month_at_390px(page: Page, live_server: LiveServer) -> None:
    owner = seat("omega")
    page.context.add_cookies(
        [{"name": "sessionid", "value": owner.client.cookies["sessionid"].value,
          "url": live_server.url}]
    )  # fmt: skip
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto(owner.url())
    page.get_by_role("link", name="보고서").focus()
    page.keyboard.press("Enter")
    expect(page.get_by_role("heading", level=1, name="보고서")).to_be_visible()
    page.get_by_role("textbox", name="달").focus()
    page.get_by_role("button", name="보기").focus()
    page.keyboard.press("Enter")
    expect(page.get_by_text("처리 건수")).to_be_visible()
    expect(page.get_by_role("link", name="PDF 받기")).to_have_attribute(
        "href", re.compile(r"report\.pdf\?month=\d{4}-\d{2}$")
    )
    _no_side_scroll(page)


def test_switching_to_change_shows_existing_orders(
    page: Page, live_server: LiveServer, staff: Seat
) -> None:
    row = {"received_at": "2026-04-13", "customer_code": "C001", "customer_name": "박말순",
           "code": "F04", "qty": "5", "unit": "포", "status": "정상"}  # fmt: skip
    with with_tenant(staff.tenant):
        snapshots.receive("orders", "h", [{"row": 2, "id": "XL1", "values": row}])
    staff.client.post(staff.url(), {"text": "[박말순] [오전 9:00] 석회고토 세포"})
    page.context.add_cookies(
        [{"name": "sessionid", "value": staff.client.cookies["sessionid"].value,
          "url": live_server.url}]
    )  # fmt: skip
    page.goto(staff.url())
    card = page.get_by_role("article", name="박말순 · 새 주문")
    existing = card.get_by_role("group", name="기존 주문")
    expect(existing).to_be_hidden()
    card.get_by_role("combobox", name="처리").select_option("change")
    expect(existing.get_by_role("checkbox", name=re.compile("박말순 · 석회고토"))).to_be_visible()
