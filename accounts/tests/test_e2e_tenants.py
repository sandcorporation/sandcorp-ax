"""테넌트 관리 e2e: 키보드만으로 시연 만들기·삭제, 주소 바꾸기·정지. 390px·낭독기 이름."""

import os

import pytest
from django.contrib.auth.models import User
from django.test import Client
from playwright.sync_api import Page, expect
from pytest_django.live_server_helper import LiveServer

from accounts import members

pytestmark = [pytest.mark.e2e, pytest.mark.timeout(3, func_only=True)]

SHOTS = os.environ.get("AX_SHOTS", "")
"""사진을 남길 폴더(눈 확인용). 비우면 찍지 않는다."""


@pytest.fixture
def ops_cookie(transactional_db: None) -> str:
    user = User.objects.create(username="ops@example.test", email="ops@example.test", is_staff=True)
    client = Client()
    client.force_login(user)
    return client.cookies["sessionid"].value


def _open(page: Page, live_server: LiveServer, cookie: str) -> None:
    page.context.add_cookies([{"name": "sessionid", "value": cookie, "url": live_server.url}])
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto("/ops/tenants/")


def _no_side_scroll(page: Page, shot: str = "") -> None:
    page.wait_for_load_state("load")
    wide = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
    assert wide <= 0, f"가로 스크롤 {wide}px"
    if SHOTS and shot:
        page.screenshot(path=f"{SHOTS}/{shot}.png", full_page=True)


def test_keyboard_demo_tenant_and_delete_at_390px(
    page: Page, live_server: LiveServer, ops_cookie: str
) -> None:
    _open(page, live_server, ops_cookie)
    form = page.get_by_role("form", name="새 테넌트")
    form.get_by_role("textbox", name="고객사 이름").focus()
    page.keyboard.insert_text("가람 사무용품")
    page.keyboard.press("Tab")
    page.keyboard.insert_text("garam")
    page.keyboard.press("Tab")
    page.keyboard.press("Tab")
    expect(form.get_by_role("checkbox", name="첫 관리자는 나")).to_be_focused()
    page.keyboard.press("Space")
    page.keyboard.press("Enter")

    expect(page.get_by_role("status")).to_have_text("테넌트 「가람 사무용품」를 만들었습니다.")
    row = page.get_by_role("row").filter(has_text="가람 사무용품")
    expect(row).to_contain_text("시연")
    _no_side_scroll(page, "demo")

    row.get_by_role("button", name="가람 사무용품 삭제").focus()
    page.keyboard.press("Enter")
    confirm = page.get_by_role("dialog", name="가람 사무용품 삭제")
    expect(confirm.get_by_role("textbox", name="확인할 고객사 이름")).to_be_focused()
    _no_side_scroll(page, "delete")
    page.keyboard.insert_text("가람 사무용품")
    page.keyboard.press("Enter")
    expect(page.get_by_role("status")).to_have_text("「가람 사무용품」을 지웠습니다.")
    expect(page.get_by_role("status")).to_be_focused()
    expect(page.get_by_text("테넌트가 없습니다.")).to_be_visible()


def test_keyboard_change_address_and_suspend_at_390px(
    page: Page, live_server: LiveServer, ops_cookie: str
) -> None:
    members.create_tenant(
        slug="garam", name="가람 농자재", admin_email="wrong@garam.example.test", by=None
    )
    _open(page, live_server, ops_cookie)
    row = page.get_by_role("row").filter(has_text="가람 농자재")
    row.get_by_role("button", name="가람 농자재 첫 관리자 주소 바꾸기").focus()
    page.keyboard.press("Enter")
    change = page.get_by_role("dialog", name="가람 농자재 첫 관리자 주소 바꾸기")
    expect(change.get_by_role("textbox", name="새 메일")).to_be_focused()
    page.keyboard.insert_text("boss@garam.example.test")
    page.keyboard.press("Enter")
    expect(row).to_contain_text("boss@garam.example.test")
    expect(page.get_by_role("status")).to_be_focused()  # 초대 메일 결과 알림
    _no_side_scroll(page, "changed")

    row.get_by_role("button", name="가람 농자재 정지").focus()
    page.keyboard.press("Enter")
    confirm = page.get_by_role("dialog", name="가람 농자재 정지")
    expect(confirm.get_by_role("button", name="그만두기")).to_be_focused()
    page.keyboard.press("Tab")
    page.keyboard.press("Enter")
    expect(page.get_by_role("status")).to_have_text("「가람 농자재」를 정지했습니다.")
    expect(row).to_contain_text("정지")
    row.get_by_role("button", name="가람 농자재 되살리기").focus()
    page.keyboard.press("Enter")
    expect(row).to_contain_text("사용 중")
    _no_side_scroll(page)


def test_a_bad_address_name_takes_focus_below_the_list(
    page: Page, live_server: LiveServer, ops_cookie: str
) -> None:
    for n in range(8):  # 목록이 길어 새 테넌트 칸이 화면 밖이다
        members.create_tenant(
            slug=f"farm{n}", name=f"농원{n}", admin_email=f"a{n}@example.test", by=None
        )
    _open(page, live_server, ops_cookie)
    form = page.get_by_role("form", name="새 테넌트")
    form.get_by_role("textbox", name="고객사 이름").fill("가람")
    slug = form.get_by_role("textbox", name="주소 이름")
    slug.fill("Garam 1")
    form.get_by_role("checkbox", name="첫 관리자는 나").check()
    slug.press("Enter")

    expect(form.get_by_role("alert")).to_have_text("영문 소문자·숫자·하이픈(-)만 씁니다.")
    expect(slug).to_be_focused()
    expect(slug).to_be_in_viewport()
    expect(slug).to_have_accessible_description("영문 소문자·숫자·하이픈(-)만 씁니다.")


def test_an_error_after_the_skip_link_takes_focus(
    page: Page, live_server: LiveServer, ops_cookie: str
) -> None:
    members.create_tenant(slug="garam", name="가람", admin_email="a@example.test", by=None)
    _open(page, live_server, ops_cookie)
    page.keyboard.press("Tab")
    page.keyboard.press("Enter")  # 「본문으로 건너뛰기」 — 주소에 조각이 남는다
    expect(page).to_have_url(live_server.url + "/ops/tenants/#main")
    form = page.get_by_role("form", name="새 테넌트")
    form.get_by_role("textbox", name="고객사 이름").fill("가람")
    slug = form.get_by_role("textbox", name="주소 이름")
    slug.fill("garam")
    form.get_by_role("checkbox", name="첫 관리자는 나").check()
    slug.press("Enter")

    expect(form.get_by_role("alert")).to_have_text("이미 있는 주소 이름입니다.")
    # 주소 조각의 초점은 쪽을 다 읽고 처음 그릴 때 온다 — 그 뒤를 본다
    page.wait_for_load_state()
    page.evaluate("new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
    expect(slug).to_be_focused()
    expect(slug).to_be_in_viewport()
