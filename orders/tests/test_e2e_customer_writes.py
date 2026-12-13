"""거래처 쓰기 e2e(명세 #215 시나리오 10): 실패한 쓰기를 다시 보내기·직접 넣음·버리기, 그리고
관리 역할의 체크칸을 키보드로. 390px 에서 옆으로 넘치지 않는다."""

from __future__ import annotations

from collections.abc import Generator

import pytest
from playwright.sync_api import Page, expect
from pytest_django.live_server_helper import LiveServer

from accounts.testing import Seat, seat
from orders.tests.test_customers import _step
from orders.tests.test_ledger_writes import NEW_ROW, _drafted, _report

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.timeout(3, func_only=True),
    pytest.mark.usefixtures("recorded_drafts"),
]
FAILED = {"error": "저장 실패: 디스크"}


@pytest.fixture
def owner(transactional_db: None) -> Seat:
    return seat("alpha")


@pytest.fixture
def failed(owner: Seat) -> Generator[Seat]:
    first, _ = _drafted(owner)
    _step(owner, first, "write", **NEW_ROW)
    _report(owner, "failed", FAILED)
    yield owner


def _phone(page: Page, live_server: LiveServer, who: Seat, path: str) -> None:
    page.set_viewport_size({"width": 390, "height": 844})
    page.context.add_cookies(
        [{"name": "sessionid", "value": who.client.cookies["sessionid"].value,
          "url": live_server.url}]
    )  # fmt: skip
    page.goto(live_server.url + who.url(path))


def _fits(page: Page) -> None:
    assert page.evaluate("document.documentElement.scrollWidth") <= 390


def test_failed_write_is_resent_entered_by_hand_and_discarded(
    page: Page, live_server: LiveServer, failed: Seat
) -> None:
    _phone(page, live_server, failed, "writes/customers/")
    stopped = page.get_by_role("article", name="들녘농원 거래처 쓰기, 멈춤: 저장 실패: 디스크")
    expect(stopped).to_be_visible()
    _fits(page)

    page.get_by_role("button", name="들녘농원 다시 보내기").focus()
    page.keyboard.press("Enter")
    writing = page.get_by_role("article", name="들녘농원 거래처 쓰기, 쓰는 중")
    expect(writing).to_be_focused()

    _report(failed, "failed", FAILED)
    page.reload()
    page.get_by_role("link", name="들녘농원 직접 넣음").click()
    code = page.get_by_role("textbox", name="장부에 넣은 코드")
    expect(code).to_be_focused()
    code.fill("C100")
    page.keyboard.press("Enter")
    waiting = page.get_by_role("article", name="들녘농원 거래처 쓰기, 사본 대기")
    expect(waiting).to_be_focused()
    expect(waiting.get_by_label("들녘농원 장부에 적을 칸")).to_contain_text("010-0000-9999")
    expect(waiting).to_contain_text("엑셀 거래처 탭에 코드 C100 로 적으면 맞춥니다")
    _fits(page)

    page.get_by_role("link", name="들녘농원 버리기").click()
    ask = page.get_by_role("alertdialog")
    expect(ask).to_contain_text("되돌릴 수 없습니다")
    expect(page.get_by_role("link", name="그대로 두기")).to_be_focused()
    page.keyboard.press("Escape")
    expect(page.get_by_role("link", name="들녘농원 버리기")).to_be_focused()
    page.keyboard.press("Enter")
    ask.get_by_role("button", name="들녘농원 버리기").click()
    expect(page.get_by_role("heading", name="거래처 쓰기가 없습니다")).to_be_visible()


def test_ledger_writer_is_granted_by_keyboard(
    page: Page, live_server: LiveServer, owner: Seat
) -> None:
    seat("alpha", role="staff")
    _phone(page, live_server, owner, "members/roles/")
    box = page.get_by_role("checkbox", name="staff@alpha.example.test 거래처 장부 쓰기")
    box.focus()
    page.keyboard.press("Space")
    expect(page.get_by_text("거래처 장부 쓰기 줌")).to_be_visible()
    expect(box).to_be_checked()
    expect(box).to_be_focused()
    _fits(page)
