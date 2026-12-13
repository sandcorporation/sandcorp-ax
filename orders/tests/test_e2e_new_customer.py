"""새 거래처 e2e: 확인함에서 키보드로 「새 거래처」→ 등록 초안, 빈 칸이면 첫 오류 칸에 초점,
390px 에서 옆으로 넘치지 않는다. 거래처 단추를 눌러도 주문 칸에서 고친 것은 남는다."""

from __future__ import annotations

from collections.abc import Generator

import pytest
from playwright.sync_api import Page, expect
from pytest_django.live_server_helper import LiveServer
from sandcorp_kit.core.context import with_tenant

from accounts.testing import Seat, seat
from intake.models import Message
from orders.models import OrderLine
from orders.tests.test_customers import HEAD, _load, _paste, _two

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.timeout(3, func_only=True),
    pytest.mark.usefixtures("recorded_drafts"),
]


@pytest.fixture
def received(transactional_db: None) -> Generator[tuple[Seat, Message]]:
    who = seat("alpha")
    _load(who)
    first, _ = _two(who)
    yield who, first


def test_new_customer_draft_by_keyboard_on_a_phone(
    page: Page, live_server: LiveServer, received: tuple[Seat, Message]
) -> None:
    who, first = received
    page.set_viewport_size({"width": 390, "height": 844})
    page.context.add_cookies(
        [{"name": "sessionid", "value": who.client.cookies["sessionid"].value,
          "url": live_server.url}]
    )  # fmt: skip
    page.goto(who.url(f"?m={first.pk}"))
    page.get_by_role("button", name="새 거래처", exact=True).focus()
    page.keyboard.press("Enter")
    name = page.get_by_role("textbox", name="이름")
    expect(name).to_have_value("들녘농원")
    expect(name).to_be_focused()  # 맨 위 제목이 아니라 폼으로 간다
    assert name.evaluate("e => e.getBoundingClientRect().bottom <= innerHeight")
    assert page.evaluate("document.documentElement.scrollWidth") <= 390
    name.fill("")
    page.keyboard.press("Enter")  # 도우미가 없으면 첫 단추는 「등록 뒤 다시 맞추기」
    expect(name).to_be_focused()
    expect(name).to_have_attribute("aria-invalid", "true")
    expect(name).to_have_accessible_description("이름을 적으세요")
    assert page.evaluate("document.documentElement.scrollWidth") <= 390


def test_a_customer_button_keeps_what_was_fixed_on_the_order(
    page: Page, live_server: LiveServer, transactional_db: None
) -> None:
    who = seat("alpha")
    _load(who)
    (m,) = _paste(who, HEAD + "[길동농장] [오전 9:00] 상토 10포 010-0000-1007\n석회고토 3포")
    page.context.add_cookies(
        [{"name": "sessionid", "value": who.client.cookies["sessionid"].value,
          "url": live_server.url}]
    )  # fmt: skip
    page.goto(who.url(f"?m={m.pk}"))
    drop, date = page.get_by_role("checkbox", name="2줄 빼기"), page.get_by_label("배송일")
    drop.check()
    date.fill("2026-04-20")

    # 거래처를 안 고른 400 뒤에도 값이 남고, 다시 그린 화면의 단추는 받아들여진다(#383)
    page.get_by_text("다른 거래처", exact=True).first.click()
    page.get_by_role("button", name="이 거래처로 맞추기").click()
    expect(page.get_by_text("거래처를 고르세요").first).to_be_visible()
    expect(drop).to_have_count(0)
    expect(date).to_have_value("2026-04-20")

    page.get_by_role("button", name="선우길과 같음").click()

    expect(page.get_by_text("맞춤 끝")).to_be_visible()
    expect(drop).to_have_count(0)
    expect(date).to_have_value("2026-04-20")
    page.locator('button[value="confirm"]').click()
    expect(page.get_by_text("확인했습니다")).to_be_visible()
    with with_tenant(who.tenant):
        [line] = OrderLine.objects.all()
    assert (line.customer_code, str(line.delivery_on)) == ("C007", "2026-04-20")
