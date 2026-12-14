"""확인할 건 카드: 더한 줄의 단위, 패널에서 고른 거래처, 단추 줄의 자리(#432)."""

from __future__ import annotations

import pytest
from playwright.sync_api import Page, expect
from pytest_django.live_server_helper import LiveServer
from sandcorp_kit.core.context import with_tenant

from accounts.testing import Seat, seat
from orders.models import OrderLine
from orders.tests.test_customers import HEAD, NEW, PHONED, _load, _paste
from orders.tests.test_e2e_stale_card import _open

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.timeout(3, func_only=True),
    pytest.mark.usefixtures("recorded_drafts"),
]


def _card(page: Page, live_server: LiveServer, width: int, text: str = PHONED) -> Seat:
    who = seat("alpha")
    _load(who)
    (m, *_) = _paste(who, text)
    page.set_viewport_size({"width": width, "height": 844})
    _open(page, live_server, who, m)
    return who


def test_an_added_line_takes_the_unit_of_the_picked_item_and_keeps_it(
    page: Page, live_server: LiveServer, transactional_db: None
) -> None:
    who = _card(page, live_server, 1280)
    shown = page.url
    page.get_by_role("button", name="줄 더하기").click()
    line = page.get_by_role("group", name="품목 2")
    item, unit = line.get_by_label("품목"), line.get_by_label("단위")
    item.select_option("F04")
    expect(unit).to_have_value("포")

    page.goto(who.url("prices/"))
    page.goto(shown)
    expect(item).to_have_value("F04")
    expect(unit).to_have_value("포")
    item.select_option("M03")  # 되살린 뒤에도 채운 단위는 품목을 따라간다
    expect(unit).to_have_value("롤")
    unit.fill("박스")
    item.select_option("F04")  # 직원이 적은 단위는 덮지 않는다
    expect(unit).to_have_value("박스")


def test_the_panel_pick_is_confirmed_by_the_card_button(
    page: Page, live_server: LiveServer, transactional_db: None
) -> None:
    who = _card(page, live_server, 1280)
    panel = page.get_by_role("form", name="거래처")
    panel.locator("summary", has_text="다른 거래처").click()
    panel.locator("#cust-other").select_option("C012")
    page.locator('button[value="confirm"]').click()

    expect(page.get_by_text("확인했습니다")).to_be_visible()
    with with_tenant(who.tenant):
        [line] = OrderLine.objects.all()
    assert line.customer_code == "C012"


def _after_items(page: Page) -> bool:
    button = page.locator('button[value="confirm"]').bounding_box()
    item = page.get_by_role("group", name="품목 1").bounding_box()
    assert button and item
    return button["y"] >= item["y"] + item["height"]


def _off_tabs(page: Page) -> bool:
    bar = page.locator(".ax-tabs").bounding_box()
    actions = page.locator("form.ax-draft > .ax-actions").bounding_box()
    assert bar and actions
    return actions["y"] + actions["height"] <= bar["y"] or actions["y"] >= bar["y"] + bar["height"]


def _form_top_at_the_edge(page: Page) -> None:
    """초안 폼 머리가 화면 끝에 걸치는 자리 — 붙박이 줄이 폼 위에 박히던 곳."""
    page.get_by_role("form", name="초안").evaluate(
        "f => scrollBy(0, f.getBoundingClientRect().top - innerHeight + 90)"
    )


@pytest.mark.parametrize("width", [1280, 390])
def test_a_card_with_the_panel_keeps_the_action_row_after_the_items(
    page: Page, live_server: LiveServer, transactional_db: None, width: int
) -> None:
    _card(page, live_server, width)
    assert _after_items(page) and (width == 1280 or _off_tabs(page))
    _form_top_at_the_edge(page)
    assert _after_items(page) and (width == 1280 or _off_tabs(page))


def test_the_sticky_action_row_is_not_left_under_the_tabs_at_390px(
    page: Page, live_server: LiveServer, transactional_db: None
) -> None:
    _card(page, live_server, 390, HEAD + "[박말순] [오전 9:00] 상토 10포\n장갑")
    expect(page.get_by_text("품목일 수 있음").first).to_be_visible()
    actions = page.locator("form.ax-draft > .ax-actions")
    assert _off_tabs(page)
    _form_top_at_the_edge(page)
    expect(actions).to_have_css("position", "static")
    assert _off_tabs(page)
    # 폼 머리가 올라온 뒤에는 다시 화면 끝에 붙는다
    page.get_by_role("form", name="초안").evaluate(
        "f => scrollBy(0, f.getBoundingClientRect().top - 100)"
    )
    expect(actions).to_have_css("position", "sticky")
    assert _off_tabs(page)


def test_undoing_the_drop_after_a_blocked_confirm_removes_the_dropped_note(
    page: Page, live_server: LiveServer, transactional_db: None
) -> None:
    who = _card(page, live_server, 1280, HEAD + "[선우길] [오전 9:00] 상토 10포\n석회고토 3포")
    shown, drop = page.url, page.get_by_role("checkbox", name="1줄 빼기")
    page.get_by_label("비고").fill("문 앞")
    page.get_by_label("수량").nth(1).fill("")
    drop.check()
    page.locator('button[value="confirm"]').click()
    expect(page.get_by_text("뺀 줄: 상토 10포")).to_be_visible()

    page.goto(who.url("prices/"))
    page.goto(shown)
    drop.uncheck()
    page.get_by_label("수량").nth(1).fill("3")
    page.locator('button[value="confirm"]').click()

    expect(page.get_by_text("확인했습니다")).to_be_visible()
    with with_tenant(who.tenant):
        assert [x.note for x in OrderLine.objects.all()] == ["문 앞", "문 앞"]


def test_the_panel_pick_stays_after_adding_a_line(
    page: Page, live_server: LiveServer, transactional_db: None
) -> None:
    who = _card(page, live_server, 1280, NEW)
    panel = page.get_by_role("form", name="거래처")
    panel.get_by_role("button", name="새 거래처").click()
    panel.locator("summary", has_text="같음으로 바꾸기").click()
    panel.locator("#cust-same").select_option("C012")
    page.get_by_role("button", name="줄 더하기").click()

    expect(panel.locator("#cust-same")).to_have_value("C012")
    expect(panel.get_by_text("고른 거래처 · 확인 전")).to_be_visible()
    line = page.get_by_role("group", name="품목 2")
    line.get_by_label("품목").select_option("F04")
    line.get_by_label("수량").fill("2")
    page.locator('button[value="confirm"]').click()

    expect(page.get_by_text("확인했습니다")).to_be_visible()
    with with_tenant(who.tenant):
        assert [x.customer_code for x in OrderLine.objects.all()] == ["C012", "C012"]


def test_the_last_of_the_two_panel_picks_wins(
    page: Page, live_server: LiveServer, transactional_db: None
) -> None:
    who = _card(page, live_server, 390, HEAD + "[길동농장] [오전 9:00] 상토 10포 010-0000-1004")
    panel = page.get_by_role("form", name="거래처")
    first = panel.get_by_role("radio").first
    first.check()
    panel.locator("summary", has_text="다른 거래처").click()
    panel.locator("#cust-other").select_option("C012")
    expect(first).not_to_be_checked()
    first.check()
    expect(panel.locator("#cust-other")).to_have_value("")
    panel.locator("#cust-other").select_option("C011")
    page.locator('button[value="confirm"]').click()

    expect(page.get_by_text("확인했습니다")).to_be_visible()
    with with_tenant(who.tenant):
        assert [x.customer_code for x in OrderLine.objects.all()] == ["C011"]


def test_one_of_two_dropped_lines_comes_back_after_a_blocked_confirm(
    page: Page, live_server: LiveServer, transactional_db: None
) -> None:
    who = _card(page, live_server, 1280, HEAD + "[선우길] [오전 9:00] 상토 10포\n석회고토 3포")
    shown, confirm = page.url, page.locator('button[value="confirm"]')
    page.get_by_role("checkbox", name="1줄 빼기").check()
    page.get_by_role("checkbox", name="2줄 빼기").check()
    confirm.click()
    expect(page.get_by_text("빈 칸: 품목 줄")).to_be_visible()
    confirm.click()
    expect(page.get_by_text("빈 칸: 품목 줄")).to_be_visible()

    page.goto(who.url("prices/"))
    page.goto(shown)
    page.get_by_role("checkbox", name="2줄 빼기").uncheck()
    confirm.click()

    expect(page.get_by_text("확인했습니다")).to_be_visible()
    with with_tenant(who.tenant):
        assert [x.item_raw for x in OrderLine.objects.all()] == ["석회고토 3포"]


def test_a_blocked_card_is_edited_on_from_where_it_stands(
    page: Page, live_server: LiveServer, transactional_db: None
) -> None:
    """뺀 줄을 그 자리에서 되살리고, 채운 단위는 다시 그린 칸에서도 품목을 따라간다(#465)."""
    who = _card(page, live_server, 390, PHONED + "\n석회고토 3포")
    page.get_by_role("button", name="줄 더하기").click()
    added = page.get_by_role("group", name="품목 3")
    item, unit = added.get_by_label("품목"), added.get_by_label("단위")
    item.select_option("F04")
    expect(unit).to_have_value("포")
    first = page.get_by_role("group", name="품목 1").get_by_label("수량")
    first.fill("7")
    drop, note = page.get_by_role("checkbox", name="1줄 빼기"), page.get_by_text("뺀 줄: 상토 10포")
    drop.press("Space")
    panel = page.get_by_role("form", name="거래처")
    panel.locator("summary", has_text="다른 거래처").click()
    panel.locator("#cust-other").select_option("C012")
    confirm = page.locator('button[value="confirm"]')
    confirm.press("Enter")  # 더한 줄의 수량이 비어 막힌다

    expect(page.get_by_text("빈 칸: 3줄 수량")).to_be_visible()  # 뺀 줄까지 센 화면의 번호
    expect(added.get_by_label("수량")).to_have_attribute("aria-invalid", "true")
    expect(note).to_be_visible()
    item.select_option("M03")
    expect(unit).to_have_value("롤")
    drop.focus()
    at = page.evaluate("scrollY")
    drop.press("Space")
    expect(drop).to_be_focused()
    expect(note).to_be_hidden()
    expect(first).to_have_value("7")
    assert page.evaluate("scrollY") == at > 0
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    added.get_by_label("수량").fill("2")
    confirm.press("Enter")

    expect(page.get_by_text("확인했습니다")).to_be_visible()
    with with_tenant(who.tenant):
        got = sorted((x.code, int(x.qty), x.unit) for x in OrderLine.objects.all())
    assert got == [("F04", 3, "포"), ("M03", 2, "롤"), ("M05", 7, "포")]
