"""직원 화면 e2e: 키보드만으로 초대, 390px 가로 스크롤 없음, 낭독기 이름."""

import pytest
from django.contrib.auth.models import User
from django.test import Client
from playwright.sync_api import Page, expect
from pytest_django.live_server_helper import LiveServer

from accounts.testing import Seat, seat

pytestmark = [pytest.mark.e2e, pytest.mark.timeout(3, func_only=True)]


@pytest.fixture
def owner(transactional_db: None) -> Seat:
    return seat("alpha")


def _no_side_scroll(page: Page) -> None:
    page.wait_for_load_state("load")  # 스타일이 붙기 전에 재지 않는다
    wide = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
    assert wide <= 0, f"가로 스크롤 {wide}px"


def test_keyboard_only_invite_at_390px(page: Page, live_server: LiveServer, owner: Seat) -> None:
    page.context.add_cookies(
        [{"name": "sessionid", "value": owner.client.cookies["sessionid"].value,
          "url": live_server.url}]
    )  # fmt: skip
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto(owner.url("members/"))
    _no_side_scroll(page)

    invite = page.get_by_role("form", name="초대")
    invite.get_by_role("textbox", name="초대할 메일").focus()
    page.keyboard.insert_text("newbie@alpha.example.test")
    page.keyboard.press("Tab")
    expect(invite.get_by_role("combobox", name="역할")).to_be_focused()
    page.keyboard.press("Tab")
    expect(invite.get_by_role("button", name="초대 메일 보내기")).to_be_focused()
    page.keyboard.press("Enter")

    row = (
        page.get_by_role("list", name="직원")
        .get_by_role("listitem")
        .filter(has_text="newbie@alpha.example.test")
    )
    expect(row).to_contain_text("초대됨")
    expect(row).to_contain_text("직원")
    expect(page.get_by_role("status").filter(has_text="초대 메일")).to_be_focused()
    expect(page.get_by_role("definition").filter(has_text="$")).to_have_count(
        2
    )  # 한도·이번 달 비용
    _no_side_scroll(page)


def test_keyboard_only_limit_change_at_390px(
    page: Page, live_server: LiveServer, owner: Seat
) -> None:
    page.context.add_cookies(
        [{"name": "sessionid", "value": owner.client.cookies["sessionid"].value,
          "url": live_server.url}]
    )  # fmt: skip
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto(owner.url("members/"))
    _no_side_scroll(page)

    form = page.get_by_role("form", name="월 AI 한도 바꾸기")
    amount = form.get_by_role("spinbutton", name="월 AI 한도 (USD)")
    amount.focus()
    page.keyboard.press("ControlOrMeta+a")
    page.keyboard.insert_text("12.5")
    page.keyboard.press("Tab")
    expect(form.get_by_role("textbox", name="바꾼 까닭")).to_be_focused()
    page.keyboard.insert_text("성수기")
    page.keyboard.press("Tab")
    expect(form.get_by_role("button", name="한도 바꾸기")).to_be_focused()
    page.keyboard.press("Enter")

    expect(page.get_by_role("status")).to_have_text("월 AI 한도를 $12.50 로 바꿨습니다.")
    expect(page.get_by_role("status")).to_be_focused()
    expect(page.get_by_role("definition").filter(has_text="$12.50")).to_have_count(1)
    _no_side_scroll(page)


def test_keyboard_cancel_invite_with_confirm_and_block_at_390px(
    page: Page, live_server: LiveServer, owner: Seat
) -> None:
    staff = seat("alpha", role="staff")
    owner.client.post(
        owner.url("members/"), {"email": "newbie@alpha.example.test", "role": "staff"}
    )
    page.context.add_cookies(
        [{"name": "sessionid", "value": owner.client.cookies["sessionid"].value,
          "url": live_server.url}]
    )  # fmt: skip
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto(owner.url("members/"))
    _no_side_scroll(page)
    people = page.get_by_role("list", name="직원")

    people.get_by_role("button", name="newbie@alpha.example.test 초대 취소").focus()
    page.keyboard.press("Enter")
    confirm = page.get_by_role("dialog", name="초대 취소")
    expect(confirm).to_be_visible()
    expect(confirm.get_by_role("button", name="그대로 두기")).to_be_focused()
    page.keyboard.press("Escape")
    expect(confirm).to_be_hidden()
    people.get_by_role("button", name="newbie@alpha.example.test 초대 취소").focus()
    page.keyboard.press("Enter")
    page.keyboard.press("Tab")
    expect(confirm.get_by_role("button", name="초대 취소")).to_be_focused()
    page.keyboard.press("Enter")
    expect(page.get_by_role("status")).to_have_text(
        "newbie@alpha.example.test 초대를 취소했습니다."
    )
    row = people.get_by_role("listitem").filter(has_text="newbie@alpha.example.test")
    expect(row).to_contain_text("초대 취소됨")

    people.get_by_role("button", name=f"{staff.user.email} 막기").focus()
    page.keyboard.press("Enter")
    block = page.get_by_role("dialog", name=f"{staff.user.email} 막기")  # 막기는 확인을 받는다
    expect(block.get_by_role("button", name="그만두기")).to_be_focused()
    page.keyboard.press("Tab")
    page.keyboard.press("Enter")
    row = people.get_by_role("listitem").filter(has_text=staff.user.email)
    expect(row).to_contain_text("막힘")
    _no_side_scroll(page)
    row.get_by_role("button", name=f"{staff.user.email} 되살리기").focus()
    page.keyboard.press("Enter")
    expect(row).to_contain_text("사용 중")


@pytest.mark.parametrize("companies", [1, 2])
def test_focus_lands_on_the_notice_after_accepting_an_invite(
    page: Page, live_server: LiveServer, owner: Seat, companies: int
) -> None:
    """회사가 하나면 처리함으로, 여럿이면 첫 화면에 남는다 — 어느 쪽이든 초점은 알림에."""
    email = "newbie@alpha.example.test"
    seats = [owner, seat("beta")][:companies]
    for who in seats:
        who.client.post(who.url("members/"), {"email": email, "role": "staff"})
    client = Client()
    client.force_login(User.objects.get_or_create(username=email, defaults={"email": email})[0])
    page.context.add_cookies(
        [{"name": "sessionid", "value": client.cookies["sessionid"].value, "url": live_server.url}]
    )
    page.goto("/")
    page.get_by_role("button", name=f"{owner.tenant.name} 초대 받아들이기").click()

    said = page.get_by_text(f"{owner.tenant.name} 초대를 받아들였습니다.")
    expect(said).to_be_visible()
    expect(page.locator(":focus")).to_contain_text("초대를 받아들였습니다.")
