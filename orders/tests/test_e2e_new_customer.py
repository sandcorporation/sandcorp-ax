"""새 거래처 e2e: 확인함에서 키보드로 「새 거래처」→ 등록 초안, 빈 칸이면 첫 오류 칸에 초점,
390px 에서 옆으로 넘치지 않는다."""

from __future__ import annotations

from collections.abc import Generator

import pytest
from playwright.sync_api import Page, expect
from pytest_django.live_server_helper import LiveServer

from accounts.testing import Seat, seat
from intake.models import Message
from orders.tests.test_customers import _load, _two

pytestmark = [pytest.mark.e2e, pytest.mark.timeout(3, func_only=True)]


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
