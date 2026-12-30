"""사람이 고른·고친 값: ax.js 뜨기 전(#484·#486·#489), 「다른 거래처」 뒤의 후보(#487·#490)."""

from __future__ import annotations

import re
from urllib.parse import parse_qs

import pytest
from playwright.sync_api import Locator, Page, expect
from pytest_django.live_server_helper import LiveServer
from sandcorp_kit.ai.providers import FakeProvider
from sandcorp_kit.core.context import with_tenant

from accounts.testing import Seat, seat
from conftest import HeldScript
from intake.models import Message
from orders.models import OrderLine
from orders.tests import test_customers
from orders.tests.test_card_draft import form
from orders.tests.test_confirm_box import _load
from orders.tests.test_e2e_keep_card import TWIN
from orders.tests.test_intake_read import _one_case, _post, _two_lines, _work

pytestmark = [pytest.mark.e2e, pytest.mark.timeout(3, func_only=True)]

# 카드의 칸 값과 단가 글
SHOWN = """() => [...document.querySelectorAll(
    'form.ax-draft :is(input, select, textarea), [data-list-price]'
)].map((e) => [e.name, e.value, e.checked, e.textContent])"""


@pytest.fixture
def who(transactional_db: None) -> Seat:
    s = seat("alpha")
    _load(s)
    return s


def _card(page: Page, live_server: LiveServer, who: Seat) -> tuple[Message, str]:
    """AI 가 읽은 두 줄(F01·F02 「포」) 카드. 거래처는 동명 후보 둘이다."""
    fake = FakeProvider().script(_one_case(), _two_lines())
    m = _post(who, fake)
    _work(fake)
    _work(fake)
    session = who.client.cookies["sessionid"].value
    page.context.add_cookies([{"name": "sessionid", "value": session, "url": live_server.url}])
    return m, live_server.url + who.url(f"?m={m.pk}")


def _save(who: Seat, m: Message, action: str = "keep", **extra: str) -> None:
    data = form(m, who, action=action, **extra)
    assert who.client.post(who.url(f"m/{m.pk}/"), data).status_code == 303


def _posts(page: Page) -> list[str]:
    sent: list[str] = []
    page.on("request", lambda r: sent.append(r.post_data or "") if r.method == "POST" else None)
    return sent


def _before_script(page: Page, url: str, held: HeldScript) -> list[str]:
    held.hold()
    page.goto(url, wait_until="commit")
    return _posts(page)


def _code(page: Page, i: int) -> Locator:
    return page.locator(f'select[name="code-{i}"]')


def _unit(page: Page, i: int) -> Locator:
    return page.locator(f'input[name="unit-{i}"]')


def _choose(page: Page, select: Locator, code: str) -> None:
    """목록에서 사람처럼 고른다. select_option 의 change 는 isTrusted 가 아니다.

    목록을 펼치고 그 안에서 고른다 — 마우스로 고를 때처럼 페이지에는 change 만 오고 keydown 은 없다.
    """
    steps = select.evaluate(
        "(el, code) => [...el.options].findIndex((o) => o.value === code) - el.selectedIndex", code
    )
    select.click()
    for _ in range(abs(steps)):
        page.keyboard.press("ArrowDown" if steps > 0 else "ArrowUp")
    page.keyboard.press("Enter")
    expect(select).to_have_value(code)


def _pick_other(page: Page, code: str) -> None:
    _choose(page, page.get_by_role("combobox", name="다른 거래처"), code)


def _away(page: Page, live_server: LiveServer, who: Seat) -> None:
    page.goto(live_server.url + who.url("prices/"))


def _qty(page: Page, i: int) -> Locator:
    return page.locator(f'input[name="qty-{i}"]')


def _radio(page: Page, code: str) -> Locator:
    return page.locator(f'input[name="customer"][value="{code}"]')


def test_products_picked_before_the_script_fill_the_price_and_units(
    page: Page, live_server: LiveServer, who: Seat, slow_js: HeldScript
) -> None:
    m, url = _card(page, live_server, who)
    _save(who, m, **{"unit-0": "", "unit-1": "포", "auto-1": "포"})
    posts = _before_script(page, url, slow_js)
    _code(page, 0).select_option("M01")
    _code(page, 1).select_option("M01")
    expect(_unit(page, 0)).to_have_value("")  # 아직 스크립트 전이다
    slow_js.release()

    expect(_unit(page, 0)).to_have_value("롤")
    expect(_unit(page, 1)).to_have_value("롤")  # 채웠던 단위는 따라간다
    expect(page.locator("[data-list-price]")).to_have_text(["38000", "38000"])
    assert posts == []


def test_units_staff_wrote_stay_when_the_script_arrives_late(
    page: Page, live_server: LiveServer, who: Seat, slow_js: HeldScript
) -> None:
    m, url = _card(page, live_server, who)
    _save(who, m, "add_line")
    _save(who, m, "add_line")
    auto = {"unit-1": "포", "auto-1": "포", "code-3": "F02", "unit-3": "포", "auto-3": "포"}
    _save(who, m, **auto)
    _before_script(page, url, slow_js)
    _code(page, 0).select_option("M01")  # 서버가 그린 단위
    _unit(page, 1).fill("말")  # 채웠던 단위를 고친다
    _code(page, 1).select_option("M01")
    _code(page, 2).select_option("M01")  # 빈 칸에 적는다
    _unit(page, 2).fill("통")
    _unit(page, 3).fill("")  # 채웠던 단위를 지운다
    slow_js.release()

    price = page.locator("[data-list-price]")
    expect(price).to_have_text(["38000", "38000", "38000", "21500"])  # 스크립트가 돌았다
    for i, unit in enumerate(["포", "말", "통", ""]):
        expect(_unit(page, i)).to_have_value(unit)


def test_an_untouched_card_is_left_alone_when_the_script_arrives_late(
    page: Page, live_server: LiveServer, who: Seat, slow_js: HeldScript
) -> None:
    m, url = _card(page, live_server, who)
    _save(who, m, **{"unit-0": "포", "auto-0": "포", "unit-1": ""})
    posts = _before_script(page, url, slow_js)
    expect(page.get_by_role("button", name="줄 더하기")).to_be_visible()
    drawn = page.evaluate(SHOWN)
    slow_js.release()
    page.wait_for_load_state()  # ax.js 가 돈 뒤다

    assert page.evaluate(SHOWN) == drawn
    assert posts == []


def test_a_customer_picked_before_the_script_is_read_again_once(
    page: Page, live_server: LiveServer, who: Seat, slow_js: HeldScript
) -> None:
    _, url = _card(page, live_server, who)
    posts = _before_script(page, url, slow_js)
    _pick_other(page, "C001")
    slow_js.release()

    expect(page.get_by_role("button", name="손으로 채우기")).to_be_visible()
    page.wait_for_load_state()
    [sent] = posts
    assert "customer_other=C001" in sent and "action=reread" in sent


def test_a_customer_picked_before_the_script_wins_over_the_kept_one(
    page: Page, live_server: LiveServer, who: Seat, slow_js: HeldScript
) -> None:
    _, url = _card(page, live_server, who)
    page.goto(url)
    page.locator('input[name="qty-0"]').fill("7")
    page.locator('input[name="customer"][value="C004"]').focus()
    page.keyboard.press("ArrowDown")  # 보내기 전에 남는다
    page.goto(live_server.url + who.url("prices/"))
    posts = _before_script(page, url, slow_js)
    _pick_other(page, "C001")
    slow_js.release()

    expect(page.get_by_role("button", name="손으로 채우기")).to_be_visible()
    [sent] = posts
    assert "customer_other=C001" in sent and "customer=C016" not in sent
    assert "qty-0=7" in sent  # 고치던 값도 함께 실린다


def test_keys_still_moving_over_customers_wait_after_a_late_script(
    page: Page, live_server: LiveServer, who: Seat, slow_js: HeldScript
) -> None:
    _, url = _card(page, live_server, who)
    posts = _before_script(page, url, slow_js)
    page.locator('input[name="customer"][value="C004"]').focus()
    page.keyboard.press("ArrowDown")
    expect(page.locator('input[name="customer"][value="C016"]')).to_be_checked()
    slow_js.release()
    page.wait_for_load_state()
    assert posts == []

    page.keyboard.press("Enter")
    expect(page.get_by_role("button", name="손으로 채우기")).to_be_visible()
    [sent] = posts
    assert "customer=C016" in sent


def test_restored_values_do_not_read_again(
    page: Page, live_server: LiveServer, who: Seat, slow_js: HeldScript
) -> None:
    _, url = _card(page, live_server, who)
    page.goto(url)
    picked = page.locator('input[name="customer"][value="C016"]')
    page.locator('input[name="customer"][value="C004"]').focus()
    page.keyboard.press("ArrowDown")
    page.goto(live_server.url + who.url("prices/"))
    posts = _before_script(page, url, slow_js)
    slow_js.release()
    expect(picked).to_be_checked()  # 남겨 둔 값이 돌아왔다

    page.reload()
    expect(picked).to_be_checked()
    page.go_back()
    page.go_forward()
    expect(picked).to_be_checked()
    assert posts == []


def test_a_redrawn_save_error_does_not_read_again(
    page: Page, live_server: LiveServer, who: Seat, slow_js: HeldScript
) -> None:
    _, url = _card(page, live_server, who)
    posts = _before_script(page, url, slow_js)
    page.locator('input[name="qty-0"]').fill("")
    _pick_other(page, "C001")
    page.locator('button[value="confirm"]').click()  # 스크립트 없이 보낸다
    expect(page.get_by_text("확인하지 못했습니다")).to_be_visible()
    slow_js.release()
    page.wait_for_load_state()

    expect(page.get_by_role("combobox", name="거래처")).to_have_value("C001")
    [sent] = posts
    assert "action=confirm" in sent


def test_edits_made_before_the_script_win_over_the_kept_ones(
    page: Page, live_server: LiveServer, who: Seat, slow_js: HeldScript
) -> None:
    _, url = _card(page, live_server, who)
    page.goto(url)
    for i in (0, 1):
        _qty(page, i).fill("7")
    _unit(page, 0).fill("말")
    _away(page, live_server, who)
    _before_script(page, url, slow_js)
    _unit(page, 0).fill("통")
    _qty(page, 0).fill("9")  # 아직 치는 중이다(change 전)
    slow_js.release()

    expect(_qty(page, 1)).to_have_value("7")  # 손대지 않은 칸은 되살아난다
    expect(_qty(page, 0)).to_have_value("9")
    expect(_unit(page, 0)).to_have_value("통")

    _away(page, live_server, who)
    page.goto(url)
    for field, was in ((_qty(page, 0), "9"), (_qty(page, 1), "7"), (_unit(page, 0), "통")):
        expect(field).to_have_value(was)


def test_a_product_picked_before_the_script_keeps_its_unit_and_price(
    page: Page, live_server: LiveServer, who: Seat, slow_js: HeldScript
) -> None:
    m, url = _card(page, live_server, who)
    _save(who, m, **{"unit-0": ""})
    page.goto(url)
    _code(page, 0).select_option("M01")  # 단위는 「롤」이 채워진다
    _code(page, 1).select_option("M01")  # 읽은 「포」는 남는다
    expect(_unit(page, 0)).to_have_value("롤")
    _away(page, live_server, who)
    _before_script(page, url, slow_js)
    _choose(page, _code(page, 0), "F02")
    _unit(page, 1).fill("")  # 지운 단위를 남긴 품목이 다시 채우지 않는다
    slow_js.release()

    expect(page.locator("[data-list-price]")).to_have_text(["21500", "38000"])
    expect(_code(page, 0)).to_have_value("F02")
    expect(_unit(page, 0)).to_have_value("포")  # 남긴 「롤」은 앞 품목의 것이다
    expect(_code(page, 1)).to_have_value("M01")
    expect(_unit(page, 1)).to_have_value("")


def _sent(posts: list[str]) -> tuple[str, str]:
    """한 번 나간 다시 읽기의 (후보 고르기, 「다른 거래처」)."""
    [sent] = posts
    data = parse_qs(sent, keep_blank_values=True)
    assert data["action"] == ["reread"]
    return data["customer"][0], data["customer_other"][0]


@pytest.mark.parametrize("revisit", [False, True])
def test_a_candidate_picked_over_the_other_customer_is_read_again_once(
    page: Page, live_server: LiveServer, who: Seat, revisit: bool
) -> None:
    _, url = _card(page, live_server, who)
    page.goto(url)
    other = page.get_by_role("combobox", name="다른 거래처")
    other.focus()
    page.keyboard.press("ArrowDown")  # 글쇠로 고르는 중이라 아직 보내지 않는다
    if revisit:  # 「다른 거래처」가 고른 채 다시 그려진다
        _away(page, live_server, who)
        page.goto(url)
    expect(other).to_have_value("C001")
    posts = _posts(page)
    _radio(page, "C016").click()

    expect(page.get_by_role("button", name="손으로 채우기")).to_be_visible()
    assert _sent(posts) == ("C016", "")
    _work(FakeProvider().script(_two_lines()))
    page.reload()
    expect(page.get_by_role("combobox", name="거래처")).to_have_value("C016")


@pytest.mark.parametrize("last", ["candidate", "other"])
def test_the_later_of_two_picks_wins_before_the_script(
    page: Page, live_server: LiveServer, who: Seat, slow_js: HeldScript, last: str
) -> None:
    _, url = _card(page, live_server, who)
    posts = _before_script(page, url, slow_js)
    if last == "candidate":
        _pick_other(page, "C001")
    _radio(page, "C016").click()
    if last == "other":
        _pick_other(page, "C001")
    slow_js.release()

    expect(page.get_by_role("button", name="손으로 채우기")).to_be_visible()
    assert _sent(posts) == (("C016", "") if last == "candidate" else ("C016", "C001"))


def _press(page: Page, how: str, code: str) -> None:
    """후보를 고른다(이미 눌린 후보면 다시 누른다)."""
    radio = _radio(page, code)
    if how == "mouse":
        radio.click()
    elif how == "label":
        page.locator("label.ax-opt", has=radio).locator(".ax-opt-l").click()
    elif how == "key":
        radio.focus()
        page.keyboard.press("Space")
    else:  # 다른 후보에서 화살표로 건너온다
        page.locator(f'input[name="customer"]:not([value="{code}"])').focus()
        page.keyboard.press("ArrowDown")


def _confirm(page: Page, who: Seat) -> str:
    """「확인」을 누르고 저장된 거래처를 돌려준다."""
    page.get_by_label("배송일", exact=True).fill("2026-04-20")
    page.locator('button[value="confirm"]').click()
    expect(page.get_by_text("확인했습니다")).to_be_visible()
    with with_tenant(who.tenant):
        [code] = {line.customer_code for line in OrderLine.objects.all()}
    return code


def _plain_card(page: Page, live_server: LiveServer, who: Seat) -> str:
    """거래처를 골라도 다시 읽지 않는 카드 — AI 를 끈 동명 거래처(C011·C012)의 주문."""
    test_customers._load(who)
    (m,) = test_customers._paste(who, TWIN)
    session = who.client.cookies["sessionid"].value
    page.context.add_cookies([{"name": "sessionid", "value": session, "url": live_server.url}])
    return live_server.url + who.url(f"?m={m.pk}")


@pytest.mark.usefixtures("recorded_drafts")
@pytest.mark.parametrize("how", ["mouse", "label", "key", "arrow"])
def test_the_same_candidate_pressed_again_wins_over_the_other_customer(
    page: Page, live_server: LiveServer, transactional_db: None, how: str
) -> None:
    who = seat("alpha")
    page.goto(_plain_card(page, live_server, who))
    expect(page.locator("form[data-reread]")).to_have_count(0)
    _radio(page, "C012").click()
    _pick_other(page, "C001")
    _press(page, how, "C012")

    assert _confirm(page, who) == "C012"


@pytest.mark.usefixtures("recorded_drafts")
def test_the_kept_values_and_past_orders_follow_the_candidate_pressed_again(
    page: Page, live_server: LiveServer, transactional_db: None
) -> None:
    who = seat("alpha")
    url = _plain_card(page, live_server, who)
    for code in ("C012", "C001"):  # 두 거래처의 장부 주문
        m = test_customers._paste(who, TWIN)[-1]
        _save(who, m, "confirm", customer=code)
    page.goto(url)
    page.get_by_label("처리").select_option("change")
    past = "() => [...new Set([...document.querySelectorAll('[data-links] label[data-customer]')]"
    past += ".filter((x) => !x.hidden).map((x) => x.dataset.customer))]"
    _radio(page, "C012").click()
    _pick_other(page, "C001")
    assert page.evaluate(past) == ["C001"]
    _radio(page, "C012").click()
    assert page.evaluate(past) == ["C012"]

    _away(page, live_server, who)
    page.goto(url)
    expect(_radio(page, "C012")).to_be_checked()
    expect(page.get_by_role("combobox", name="다른 거래처")).to_have_value("")


@pytest.mark.usefixtures("recorded_drafts")
def test_the_other_customer_picked_last_wins(
    page: Page, live_server: LiveServer, transactional_db: None
) -> None:
    who = seat("alpha")
    page.goto(_plain_card(page, live_server, who))
    for _ in range(2):
        _radio(page, "C012").click()
        _pick_other(page, "C001")

    assert _confirm(page, who) == "C001"


@pytest.mark.parametrize("how", ["mouse", "label"])
def test_a_kept_candidate_pressed_again_on_a_reread_card_wins(
    page: Page, live_server: LiveServer, who: Seat, how: str
) -> None:
    """글쇠로 고르다 만 후보가 되살아난 카드 — 눌린 채지만 아직 보내지 않았다."""
    _, url = _card(page, live_server, who)
    page.goto(url)
    page.locator('input[name="customer"][value="C004"]').focus()
    page.keyboard.press("ArrowDown")
    _away(page, live_server, who)
    page.goto(url)
    expect(page.locator("form[data-reread]")).to_have_count(1)
    expect(_radio(page, "C016")).to_be_checked()
    page.get_by_role("combobox", name="다른 거래처").focus()
    page.keyboard.press("ArrowDown")  # 글쇠로 고르는 중이라 아직 보내지 않는다
    posts = _posts(page)
    _press(page, how, "C016")

    assert _confirm(page, who) == "C016"
    assert all("action=confirm" in sent for sent in posts)


@pytest.mark.parametrize("how", ["mouse", "label", "key"])
def test_the_same_candidate_pressed_again_before_the_script_wins(
    page: Page, live_server: LiveServer, who: Seat, slow_js: HeldScript, how: str
) -> None:
    _, url = _card(page, live_server, who)
    posts = _before_script(page, url, slow_js)
    _press(page, how, "C016")
    _pick_other(page, "C001")
    _press(page, how, "C016")
    slow_js.release()
    if how == "key":  # 글쇠로 고르는 중이라 Enter 를 기다린다
        page.wait_for_load_state()
        page.keyboard.press("Enter")

    expect(page.get_by_role("button", name="손으로 채우기")).to_be_visible()
    assert _sent(posts) == ("C016", "")
    _work(FakeProvider().script(_two_lines()))
    page.reload()
    assert _confirm(page, who) == "C016"


def _menu(page: Page) -> None:
    page.locator('.ax-nav a[href$="/prices/"]').click()
    expect(page).to_have_url(re.compile("/prices/$"))


@pytest.mark.parametrize("edit", ["text", "select", "typing"])
def test_a_single_edit_made_before_the_script_is_kept(
    page: Page, live_server: LiveServer, who: Seat, slow_js: HeldScript, edit: str
) -> None:
    _, url = _card(page, live_server, who)
    _before_script(page, url, slow_js)
    if edit == "select":
        field, value = _code(page, 0), "M01"
        _choose(page, field, value)
    else:
        field, value = _qty(page, 0), "9"
        field.click()
        page.keyboard.press("Control+a")
        page.keyboard.type(value)
        if edit == "text":
            page.keyboard.press("Tab")  # 칸을 벗어나 값이 굳었다
    slow_js.release()
    page.wait_for_load_state()
    _menu(page)
    page.goto(url)

    expect(field).to_have_value(value)
    expect(page.get_by_text("저장하지 않은 값")).to_be_visible()


def test_an_edit_before_the_script_is_kept_when_older_values_are_dropped(
    page: Page, live_server: LiveServer, who: Seat, slow_js: HeldScript
) -> None:
    m, url = _card(page, live_server, who)
    page.goto(url)
    _qty(page, 0).fill("7")
    _menu(page)
    _save(who, m, **{"qty-1": "5"})  # 판이 바뀌었다
    _before_script(page, url, slow_js)
    _qty(page, 0).fill("9")
    page.keyboard.press("Tab")
    slow_js.release()
    expect(page.get_by_text("그 사이 바뀌어")).to_be_visible()
    _menu(page)
    page.goto(url)

    expect(_qty(page, 0)).to_have_value("9")
    expect(_qty(page, 1)).to_have_value("5")


def test_an_untouched_card_keeps_nothing_after_a_late_script(
    page: Page, live_server: LiveServer, who: Seat, slow_js: HeldScript
) -> None:
    m, url = _card(page, live_server, who)
    _save(who, m, note="문 앞\n후문")  # 글 칸은 줄바꿈을 버려 그린 값과 달라 보인다
    _before_script(page, url, slow_js)
    _qty(page, 0).click()  # 누르기만 한다
    slow_js.release()
    page.wait_for_load_state()
    _menu(page)

    kept = "Object.keys(sessionStorage).filter((k) => k.startsWith('ax-keep:'))"
    assert page.evaluate(kept) == []
