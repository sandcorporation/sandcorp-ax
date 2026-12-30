"""ax.js 가 뜨기 전에 고른 품목·거래처(#484): 뜬 뒤 딸린 일이 한 번, 손대지 않은 화면은 그대로."""

from __future__ import annotations

import pytest
from playwright.sync_api import Locator, Page, expect
from pytest_django.live_server_helper import LiveServer
from sandcorp_kit.ai.providers import FakeProvider

from accounts.testing import Seat, seat
from conftest import HeldScript
from intake.models import Message
from orders.tests.test_card_draft import form
from orders.tests.test_confirm_box import _load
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


def _pick_other(page: Page, code: str) -> None:
    """「다른 거래처」를 사람처럼 고른다. select_option 의 change 는 isTrusted 가 아니다.

    목록을 펼치고 그 안에서 고른다 — 마우스로 고를 때처럼 페이지에는 change 만 오고 keydown 은 없다.
    """
    other = page.get_by_role("combobox", name="다른 거래처")
    steps = other.evaluate(
        "(el, code) => [...el.options].findIndex((o) => o.value === code) - el.selectedIndex", code
    )
    other.click()
    for _ in range(steps):
        page.keyboard.press("ArrowDown")
    page.keyboard.press("Enter")
    expect(other).to_have_value(code)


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
