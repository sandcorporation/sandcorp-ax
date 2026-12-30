"""확인할 건 e2e: 키보드만으로 붙여넣기 → Enter 확인, 390px 가로 스크롤 없음, 낭독기 이름."""

import json
import re
from pathlib import Path

import pytest
from playwright.sync_api import Locator, Page, expect
from pytest_django.live_server_helper import LiveServer
from sandcorp_kit.core.context import with_tenant

from accounts.testing import Seat, seat
from conftest import HeldScript
from connector import snapshots
from connector.testing import bind_all
from intake.models import Message
from orders import reference
from orders.tests.test_confirm_box import _form

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.timeout(3, func_only=True),
    pytest.mark.usefixtures("recorded_drafts"),
]

DATA = Path(__file__).parent / "data" / "reference.json"
BATCH = "[선우길] [오전 5:50] 상토 삼십포\n[반영순] [오전 7:02] 진딧물약 세병 오늘 꼭"


@pytest.fixture
def staff(transactional_db: None) -> Seat:
    s = seat("alpha", role="staff")
    bind_all(s.tenant, "orders")
    with with_tenant(s.tenant):
        reference.replace(json.loads(DATA.read_text()))
    return s


def _no_side_scroll(page: Page) -> None:
    page.wait_for_load_state("load")  # 스타일이 붙기 전에 재지 않는다
    wide = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
    culprit = page.evaluate(
        """[...document.querySelectorAll('body *')]
        .filter((e) => e.getBoundingClientRect().right > window.innerWidth + 1)
        .slice(-3)
        .map((e) => e.tagName + '.' + e.className + ' ' + e.getBoundingClientRect().right)"""
    )
    assert wide <= 0, f"가로 스크롤 {wide}px {culprit}"


def _login(page: Page, live_server: LiveServer, who: Seat) -> None:
    page.context.add_cookies(
        [{"name": "sessionid", "value": who.client.cookies["sessionid"].value,
          "url": live_server.url}]
    )  # fmt: skip
    page.set_viewport_size({"width": 390, "height": 844})


def _press(page: Page, target: Locator, key: str = "Enter") -> None:
    target.focus()
    page.keyboard.press(key)


def _pasted(staff: Seat) -> list[Message]:
    """BATCH 두 건을 서버 요청으로 올려 둔다 — 붙여넣기를 보는 시험이 아니면 브라우저로 안 한다."""
    assert staff.client.post(staff.url(), {"text": BATCH}).status_code == 303
    with with_tenant(staff.tenant):
        return list(Message.objects.all())


def _decide(staff: Seat, m: Message, data: dict[str, str | list[str]]) -> None:
    assert staff.client.post(staff.url(f"m/{m.pk}/"), data).status_code == 303


def test_keyboard_only_paste_at_390px(page: Page, live_server: LiveServer, staff: Seat) -> None:
    _login(page, live_server, staff)
    page.goto(staff.url())
    _no_side_scroll(page)

    assert page.evaluate("document.activeElement === document.body")  # 첫 초점을 빼앗지 않는다
    page.keyboard.press("Tab")
    expect(page.get_by_role("link", name="본문으로 건너뛰기")).to_be_focused()
    page.keyboard.press("Enter")
    expect(page.get_by_role("main")).to_be_focused()

    page.get_by_role("textbox", name="받은 글 붙여넣기").focus()
    page.keyboard.insert_text(BATCH)
    page.keyboard.press("Tab")
    expect(page.get_by_role("button", name="건별로 나누기")).to_be_focused()
    page.keyboard.press("Enter")
    # 결과 알림은 초점 받은 자리(첫 초안 제목)의 설명으로 읽힌다(#172)
    expect(page.locator(":focus")).to_have_accessible_description("2건으로 나눴습니다.")

    draft = page.get_by_role("form", name="초안")
    expect(page.get_by_role("heading", level=2, name="1번 선우길")).to_be_focused()
    expect(page.get_by_role("figure", name="원문")).to_contain_text("상토 삼십포")
    expect(draft.get_by_role("combobox", name="거래처")).to_have_value("C007")
    expect(draft.get_by_role("combobox", name="품목")).to_have_value("M05")
    expect(draft.get_by_role("textbox", name="수량")).to_have_value("30")
    _no_side_scroll(page)


def test_toast_does_not_cover_discard_button_at_390px(
    page: Page, live_server: LiveServer, staff: Seat
) -> None:
    _login(page, live_server, staff)
    page.set_viewport_size({"width": 390, "height": 640})
    page.goto(staff.url())
    page.get_by_role("textbox", name="받은 글 붙여넣기").fill(BATCH)
    page.get_by_role("button", name="건별로 나누기").click()
    toast = page.locator("[data-toast]")
    expect(toast).to_have_text(re.compile("2건으로 나눴습니다"))
    discard = page.get_by_role("form", name="초안").get_by_role("button", name="버리기")
    discard.focus()  # 키보드로 닿으면 스크롤해 보인다
    covered = discard.evaluate(
        """(el) => {
            const r = el.getBoundingClientRect();
            const top = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
            return !(top === el || el.contains(top));
        }"""
    )
    assert not covered, "알림이 버리기 단추를 덮는다"


def test_keyboard_only_confirm_all_then_writes_at_390px(
    page: Page, live_server: LiveServer, staff: Seat
) -> None:
    _pasted(staff)
    _login(page, live_server, staff)
    page.goto(staff.url())

    draft = page.get_by_role("form", name="초안")
    _press(page, draft.get_by_role("button", name="확인", exact=True))
    expect(page.get_by_role("heading", level=2, name="2번 반영순")).to_be_visible()
    _press(page, draft.get_by_role("button", name="확인", exact=True))
    expect(page.get_by_role("heading", level=2, name="확인할 주문이 없습니다")).to_be_visible()

    _press(page, page.get_by_role("link", name=re.compile("^쓰기 상태")))
    writes = page.get_by_role("list", name="쓰기").get_by_role("listitem")
    expect(writes).to_have_count(2)
    expect(writes.first).to_contain_text("대기")
    _no_side_scroll(page)


def test_keyboard_only_hold_then_reopen_from_queue(
    page: Page, live_server: LiveServer, staff: Seat
) -> None:
    _pasted(staff)
    _login(page, live_server, staff)
    page.goto(staff.url())

    _press(page, page.get_by_role("form", name="초안").get_by_role("button", name="보류"))
    queue = page.get_by_role("navigation", name="확인 전·보류 건")
    expect(queue.get_by_role("link", name="1번 선우길, 보류")).to_be_visible()
    expect(page.get_by_role("heading", level=2, name="2번 반영순")).to_be_visible()

    _press(page, queue.get_by_role("link", name="1번 선우길, 보류"))
    expect(page.get_by_role("heading", level=2, name="1번 선우길")).to_be_visible()


def test_keyboard_only_drop_held_then_restore(
    page: Page, live_server: LiveServer, staff: Seat
) -> None:
    first = _pasted(staff)[0]
    _decide(staff, first, {"action": "hold"})
    _login(page, live_server, staff)
    page.goto(staff.url(f"?m={first.pk}"))

    queue = page.get_by_role("navigation", name="확인 전·보류 건")
    _press(page, page.get_by_role("form", name="초안").get_by_role("button", name="버리기"))
    expect(queue.get_by_role("link", name=re.compile("^1번 선우길"))).to_have_count(0)
    expect(page.get_by_role("heading", level=2, name="2번 반영순")).to_be_focused()
    expect(page.get_by_role("heading", level=2, name="2번 반영순")).to_have_accessible_description(
        re.compile("버렸습니다.")
    )

    _press(page, queue.get_by_text("버림 1"))
    restore = queue.get_by_role("list", name="버린 건").get_by_role(
        "button", name="1번 선우길 되살리기"
    )
    page.keyboard.press("Tab")
    expect(restore).to_be_focused()
    page.keyboard.press("Enter")
    expect(page.get_by_role("heading", level=2, name="1번 선우길")).to_be_visible()
    _no_side_scroll(page)


def test_keyboard_only_drop_last_then_restore_from_all_dropped(
    page: Page, live_server: LiveServer, staff: Seat
) -> None:
    _decide(staff, _pasted(staff)[0], {"action": "skip"})
    _login(page, live_server, staff)
    page.goto(staff.url())

    # 남은 초안이 없으면 「없습니다」 제목에 초점
    _press(page, page.get_by_role("form", name="초안").get_by_role("button", name="버리기"))
    expect(page.get_by_role("heading", level=2, name="확인할 주문이 없습니다")).to_be_focused()

    queue = page.get_by_role("navigation", name="확인 전·보류 건")
    _press(page, queue.get_by_text("버림 2"))  # 모두 버린 묶음도 되살린다(#125)
    page.keyboard.press("Tab")
    expect(queue.get_by_role("button", name="1번 선우길 되살리기")).to_be_focused()
    page.keyboard.press("Enter")
    expect(page.get_by_role("heading", level=2, name="1번 선우길")).to_be_visible()
    _no_side_scroll(page)


def test_keyboard_only_manual_excel_close(page: Page, live_server: LiveServer, staff: Seat) -> None:
    first = _pasted(staff)[0]
    _decide(staff, first, _form(first))
    _login(page, live_server, staff)
    page.goto(staff.url("writes/"))
    item = page.get_by_role("list", name="쓰기").get_by_role("listitem").filter(has_text="선우길")
    expect(item).to_contain_text("대기")
    opener = item.get_by_role("link", name="선우길 엑셀에 직접 넣음으로 닫기")
    sure = page.get_by_role("button", name="선우길 닫기")
    expect(sure).to_have_count(0)  # 한 번 눌러서는 닫히지 않는다 — 확인 단계

    _press(page, opener)
    ask = page.get_by_role("alertdialog")
    expect(ask).to_contain_text("되돌릴 수 없고")
    cancel = ask.get_by_role("link", name="그만두기")
    expect(cancel).to_be_focused()  # 되돌릴 수 없는 확인은 [그만두기]에서 시작(#131-17)
    page.keyboard.press("Escape")
    expect(page.get_by_role("alertdialog")).to_have_count(0)

    _press(page, opener)
    expect(cancel).to_be_focused()
    page.keyboard.press("Shift+Tab")
    expect(sure).to_be_focused()
    page.keyboard.press("Enter")
    expect(item).to_contain_text("닫힘")
    expect(item.get_by_role("link")).to_have_count(0)
    _no_side_scroll(page)


def _menu_link(page: Page, name: str) -> Locator:
    """390px 에서는 옆 메뉴가 숨고 더보기 서랍에 있다 — 키보드로 열어 그 안의 링크를 돌려준다."""
    page.get_by_role("button", name="더보기").focus()
    page.keyboard.press("Enter")
    drawer = page.get_by_role("dialog")
    expect(drawer).to_be_visible()
    return drawer.get_by_role("link", name=re.compile(rf"^{re.escape(name)}"))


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
        _menu_link(page, name).focus()
        page.keyboard.press("Enter")
        expect(page.get_by_role("heading", level=1, name=name)).to_be_visible()
        expect(_menu_link(page, name)).to_have_attribute("aria-current", "page")
        page.keyboard.press("Escape")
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
    _login(page, live_server, staff)
    page.goto(staff.url("dispatch/?day=2026-04-15"))
    expect(_menu_link(page, "배차표")).to_have_attribute("aria-current", "page")
    page.keyboard.press("Escape")
    pick = page.get_by_role("combobox", name=re.compile(r"^박말순 석회고토.* 회차$"))
    expect(pick).to_have_value("오전")
    _no_side_scroll(page)
    # 표시 배지가 가장 길게 붙어도 회차·기사 칸이 표 밖으로 잘리지 않는다(#111-5)
    page.evaluate(
        """() => { document.querySelector('.ax-marks').innerHTML =
        '<span class="sc-badge">엑셀에 아직 안 씀</span><span class="sc-badge">엑셀 반영 전</span>'
        + '<span class="sc-badge">출력 뒤 변경 · 수량 4포 → 5포</span>'; }"""
    )
    assert page.locator(".sc-table-scroll").evaluate("e => e.scrollWidth <= e.clientWidth")
    # 390px 에서도 회차 값(글자 칸 = 폭 - 화살표 자리 42px)과 품목이 읽힌다(#52)
    assert pick.evaluate("e => e.getBoundingClientRect().width") - 42 >= 40
    item = page.get_by_role("cell", name="석회고토 20kg 4포")
    assert item.evaluate("e => e.scrollWidth <= e.clientWidth && e.clientWidth >= 80")
    pick.focus()
    page.keyboard.press("ArrowDown")
    expect(pick).to_have_value("오후")
    page.keyboard.press("Tab")
    driver = page.get_by_role("textbox", name=re.compile(r"^박말순 석회고토.* 기사$"))
    expect(driver).to_be_focused()
    page.keyboard.insert_text("김 기사")
    _no_side_scroll(page)
    page.keyboard.press("Enter")  # 기사 칸에서 Enter 는 저장(출력 아님)
    # 초점 자리를 정하지 않은 화면은 결과 알림 자체로(#172)
    expect(page.get_by_role("status", name="오후로 1줄 옮겼습니다.")).to_be_focused()
    _press(
        page, page.get_by_role("navigation", name="배차 회차").get_by_role("link", name="오후 1")
    )
    expect(driver).to_have_value("김 기사")
    _press(page, page.get_by_role("button", name="오후 배차표 출력"))
    expect(page.get_by_role("heading", level=1, name="4/15 오후 배차표")).to_be_visible()
    expect(page.get_by_role("table")).to_contain_text("박말순")
    expect(page.get_by_role("cell", name="김 기사")).to_be_visible()
    _no_side_scroll(page)
    page.evaluate("() => { window.print = () => { document.body.dataset.printed = '1'; }; }")
    _press(page, page.get_by_role("button", name="인쇄"))
    expect(page.locator("body")).to_have_attribute("data-printed", "1")
    page.emulate_media(media="print")
    expect(page.get_by_role("button", name="인쇄")).to_be_hidden()


def test_keyboard_report_month_at_390px(page: Page, live_server: LiveServer) -> None:
    owner = seat("omega")
    page.context.add_cookies(
        [{"name": "sessionid", "value": owner.client.cookies["sessionid"].value,
          "url": live_server.url}]
    )  # fmt: skip
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto(owner.url())
    _menu_link(page, "보고서").focus()
    page.keyboard.press("Enter")
    expect(page.get_by_role("heading", level=1, name="보고서")).to_be_visible()
    page.get_by_role("textbox", name="달").focus()
    page.get_by_role("button", name="보기", exact=True).focus()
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
    _login(page, live_server, staff)
    page.goto(staff.url())
    card = page.get_by_role("form", name="초안")
    existing = card.get_by_role("group", name=re.compile("^기존 주문"))
    expect(existing).to_be_hidden()
    card.get_by_role("combobox", name="처리").select_option("change")
    expect(existing.get_by_role("checkbox", name=re.compile("박말순 · 석회고토"))).to_be_visible()


def test_picking_customer_shows_its_open_orders_at_once(
    page: Page, live_server: LiveServer, staff: Seat
) -> None:
    from orders.tests.test_dispatch import SHEET_ROW

    with with_tenant(staff.tenant):
        snapshots.receive("orders", "h", [{"row": 2, "id": "XL1", "values": SHEET_ROW}])
    assert staff.client.post(staff.url(), {"text": "상토 사십포로 바꿔줘요"}).status_code == 303
    _login(page, live_server, staff)
    page.goto(staff.url())
    links = page.get_by_role("group", name=re.compile("^기존 주문"))
    expect(links).to_contain_text("연결할 미출고 주문이 없음")

    page.get_by_role("combobox", name="거래처").select_option("C001")  # 박말순
    expect(links.get_by_role("checkbox")).to_have_count(1)
    expect(links).to_contain_text("후보 1건")
    expect(links.get_by_text("연결할 미출고 주문이 없음")).to_be_hidden()


def test_change_without_open_orders_switches_to_new_order_by_keyboard(
    page: Page, live_server: LiveServer, staff: Seat
) -> None:
    staff.client.post(staff.url(), {"text": "[박말순] [오전 9:00] 상토 사십포로 바꿔줘요"})
    _login(page, live_server, staff)
    page.goto(staff.url())
    card = page.get_by_role("form", name="초안")
    links = card.get_by_role("group", name=re.compile("^기존 주문"))
    expect(links).to_contain_text("연결할 미출고 주문이 없음")
    ok = card.get_by_role("button", name=re.compile("^원래 주문에 적용"))
    expect(ok).to_be_visible()

    _press(page, links.get_by_role("button", name="새 주문으로 바꾸기"))
    kind = card.get_by_role("combobox", name="처리")
    expect(kind).to_have_value("order")
    expect(kind).to_be_focused()
    expect(links).to_be_hidden()
    expect(card.get_by_role("button", name=re.compile("^확인"))).to_be_visible()

    kind.select_option("change")  # 처리를 고르기만 해도 단추 글이 바로 바뀐다
    expect(ok).to_be_visible()


def test_keyboard_open_from_list_focuses_case_title(
    page: Page, live_server: LiveServer, staff: Seat
) -> None:
    staff.client.post(staff.url(), {"text": BATCH})
    _login(page, live_server, staff)
    page.goto(staff.url())
    _press(page, page.get_by_role("link", name=re.compile("^2번 반영순")))
    title = page.get_by_role("heading", level=2, name="2번 반영순")
    expect(title).to_be_focused()
    page.keyboard.press("Tab")
    expect(
        page.get_by_role("form", name="초안").get_by_role("combobox", name="처리")
    ).to_be_focused()


def test_keyboard_opens_held_case_from_handoffs_with_focus_on_title(
    page: Page, live_server: LiveServer, staff: Seat
) -> None:
    staff.client.post(staff.url(), {"text": BATCH})
    _login(page, live_server, staff)
    page.goto(staff.url())
    _press(page, page.get_by_role("form", name="초안").get_by_role("button", name="보류"))
    expect(page.get_by_role("heading", level=2, name="2번 반영순")).to_be_focused()

    page.goto(staff.url("handoffs/"))
    _press(page, page.get_by_role("link", name="1번 선우길"))
    expect(page.get_by_role("heading", level=2, name="1번 선우길")).to_be_focused()


def _height(box: Locator) -> float:
    return float(box.evaluate("(e) => e.getBoundingClientRect().height"))


def test_paste_box_is_one_line_until_clicked_or_focused(
    page: Page, live_server: LiveServer, staff: Seat
) -> None:
    _login(page, live_server, staff)
    page.goto(staff.url())
    box = page.get_by_role("textbox", name="받은 글 붙여넣기")
    one_line = _height(box)
    assert one_line < 60

    box.click()  # 마우스
    assert _height(box) > one_line
    page.get_by_role("button", name="건별로 나누기").focus()
    box.fill("")
    page.keyboard.press("Tab")
    assert _height(box) == one_line

    page.keyboard.press("Shift+Tab")  # 키보드
    assert _height(box) > one_line
    page.keyboard.insert_text(BATCH)
    page.keyboard.press("Tab")
    assert _height(box) > one_line


def test_action_row_and_touch_targets_measure(
    page: Page, live_server: LiveServer, staff: Seat
) -> None:
    """버리기가 1280px 에서 확인과 같은 줄이고, 390px 되살리기·체크칸 줄은 44px 이상(#272-3·4)."""
    _decide(staff, _pasted(staff)[0], {"action": "skip"})
    _login(page, live_server, staff)
    page.set_viewport_size({"width": 1280, "height": 800})
    page.goto(staff.url())
    form = page.get_by_role("form", name="초안")
    ok = form.get_by_role("button", name="확인").bounding_box()
    discard = form.get_by_role("button", name="버리기").bounding_box()
    assert ok and discard and abs(ok["y"] - discard["y"]) < 4
    page.set_viewport_size({"width": 390, "height": 844})
    page.get_by_text("버림 1").click()
    restore = page.get_by_role("button", name="1번 선우길 되살리기").bounding_box()
    assert restore and restore["height"] >= 44
    for label in page.locator("label:has(> input[type=checkbox])").all():
        assert label.bounding_box()["height"] >= 44  # type: ignore[index]


def test_item_select_shows_its_name_at_390px(
    page: Page, live_server: LiveServer, staff: Seat
) -> None:
    """390px 품목 상자가 긴 품목 이름을 자르지 않는다(#145-11·#167-17)."""
    text = "[선우길] [오전 5:50] 들찬 NK 웃거름 18-0-16 삼십포"
    assert staff.client.post(staff.url(), {"text": text}).status_code == 303
    _login(page, live_server, staff)
    page.goto(staff.url())
    item = page.get_by_role("combobox", name="품목")
    page.wait_for_load_state("load")
    room = item.evaluate(
        """e => { const s = getComputedStyle(e);
        const c = document.createElement('canvas').getContext('2d'); c.font = s.font;
        const pad = parseFloat(s.paddingLeft) + parseFloat(s.paddingRight);
        return e.clientWidth - pad - c.measureText(e.options[e.selectedIndex].text).width }"""
    )
    assert room >= 0, f"글이 {-room:.0f}px 잘린다"


def test_card_shows_the_price_list_price_of_the_picked_item(
    page: Page, live_server: LiveServer, staff: Seat
) -> None:
    """단가(참고)는 고른 품목의 단가표 단가다(#298)."""
    text = "[선우길] [오전 5:50] 들찬 NK 웃거름 18-0-16 삼십포"
    assert staff.client.post(staff.url(), {"text": text}).status_code == 303
    _login(page, live_server, staff)
    page.goto(staff.url())
    price = page.locator("[data-list-price]")
    expect(price).to_have_text("21500")
    page.get_by_role("combobox", name="품목").select_option("F03")
    expect(price).to_have_text("5500")
    page.get_by_role("combobox", name="품목").select_option("")
    expect(price).to_have_text("없음")


def test_kind_picked_before_the_script_shows_its_boxes(
    page: Page, live_server: LiveServer, staff: Seat, slow_js: HeldScript
) -> None:
    staff.client.post(staff.url(), {"text": "[박말순] [오전 9:00] 석회고토 세포"})
    _login(page, live_server, staff)
    slow_js.hold()
    page.goto(staff.url(), wait_until="commit")
    card = page.get_by_role("form", name="초안")
    existing = card.get_by_role("group", name=re.compile("^기존 주문"))
    card.get_by_role("combobox", name="처리").select_option("change")
    expect(existing).to_be_hidden()  # 아직 스크립트 전이다
    slow_js.release()
    expect(existing).to_be_visible()


def test_customer_picked_before_the_script_shows_its_open_orders(
    page: Page, live_server: LiveServer, staff: Seat, slow_js: HeldScript
) -> None:
    from orders.tests.test_dispatch import SHEET_ROW

    with with_tenant(staff.tenant):
        snapshots.receive("orders", "h", [{"row": 2, "id": "XL1", "values": SHEET_ROW}])
    assert staff.client.post(staff.url(), {"text": "상토 사십포로 바꿔줘요"}).status_code == 303
    _login(page, live_server, staff)
    slow_js.hold()
    page.goto(staff.url(), wait_until="commit")
    links = page.get_by_role("group", name=re.compile("^기존 주문"))
    page.get_by_role("combobox", name="거래처").select_option("C001")  # 박말순
    expect(links.get_by_role("checkbox")).to_have_count(0)  # 아직 스크립트 전이다
    slow_js.release()
    expect(links.get_by_role("checkbox")).to_have_count(1)
