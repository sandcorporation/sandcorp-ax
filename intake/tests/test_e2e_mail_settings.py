"""흐름 설정 메일 칸 e2e: 키보드만으로 경로·연결·폴더·주소 저장, 복사·다시 발급 창,
390px 가로 스크롤 없음(#89·#103). 받는 주소·직원 주소 도움말은 칸 설명으로 읽힌다(#128).
연결 메일함을 고르면 연결·폴더 칸이 바로 보여 한 번 저장으로 끝난다(#157).
켜기 오류 뒤 초점은 문의 주소 칸(#147),
저장·켜기 뒤엔 누른 단추에 남고 결과 알림이 그 단추의 설명으로 읽힌다(#130·#172).
저장 오류 뒤 연결을 바꿔도 폴더 칸이 따라온다(#168).
메일 연결에서 돌아온 결과 알림도 초점 받은 제목·폴더 칸의 설명으로 읽힌다(#179).
화면에서 고른 받기 경로는 받기 권한을 더하고 돌아와도 남는다(#187). 받기 경로 「연결 메일함」의
꺼짐·까닭 글은 고른 연결을 따르고, Gmail 이 먼저 있어도 Outlook 을 골라 둔다(#188)."""

from __future__ import annotations

import re
from collections.abc import Generator
from dataclasses import asdict
from datetime import timedelta
from urllib.parse import urlsplit

import pytest
from django.db import connections
from playwright.sync_api import Page, Route, expect
from pytest_django.live_server_helper import LiveServer
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.mailbox.testing import FakeProviders

from accounts.testing import Seat, seat
from conftest import HeldScript
from intake import mail_settings, mailbox_link, mailbox_page, slack_link
from intake.mailbox_link import Outcome
from intake.models import FlowDef, FlowSettings
from intake.tests import mailbox_kit as kit
from intake.tests.mailbox_kit import ASK, CS, INBOX, connect, line, providers, stored, with_read
from intake.tests.slack_fake import FakeSlack
from mailgate import inbound

pytestmark = [pytest.mark.e2e, pytest.mark.timeout(3, func_only=True)]


def _quote_mail(who: Seat) -> None:
    with with_tenant(who.tenant):
        FlowDef.objects.create(
            key="quote_mail", name="견적 문의", source="mail", target="mail_reply",
            inlets=["forward", "mailbox"], outlets=["ours"],
        )  # fmt: skip
        FlowSettings(flow="quote_mail", enabled=False, mail_route="forward").save()
        inbound.issue("quote_mail")


@pytest.fixture
def admin(transactional_db: None) -> Generator[Seat]:
    old = slack_link.use(FakeSlack())
    with providers() as fakes:
        who = seat("alpha", role="admin")
        connect(who, fakes)
        with_read(who, fakes)
        _quote_mail(who)
        yield who
    slack_link.use(old)


@pytest.fixture
def send_only(transactional_db: None) -> Generator[tuple[Seat, FakeProviders]]:
    """Outlook 을 보내기만으로 연결한 관리자(새 Outlook 연결은 늘 이렇다)."""
    old = slack_link.use(FakeSlack())
    with providers() as fakes:
        who = seat("alpha", role="admin")
        connect(who, fakes)
        _quote_mail(who)
        yield who, fakes
    slack_link.use(old)


def _consent(
    page: Page, live_server: LiveServer, who: Seat, fakes: FakeProviders, *, deny: bool
) -> None:
    """공급자 동의 화면(바깥 https)에서 「허용」·「거부」 — 가짜 공급자가 답하고, 키트 콜백·앱
    돌아오는 길은 브라우저와 같은 세션으로 지나 브라우저를 돌아온 화면으로 보낸다.

    동의 화면으로 보내는 앱의 POST 를 잡는다. Playwright 는 리다이렉트 뒤 요청을 route 로 넘기지
    않아, 바깥 주소를 잡으면 이름 풀이에 실패한 Chrome 이 1초 뒤 다시 시도할 때야 걸린다."""

    def answer(route: Route) -> None:
        if route.request.method != "POST":
            route.fallback()
            return
        sent = route.fetch(max_redirects=0)
        away = sent.headers.get("location", "")
        if not away.startswith("https://"):
            route.fulfill(response=sent)
            return
        query = fakes.authorize(away, account="help", deny=deny)
        try:
            r = who.client.get(kit.CALLBACK, query)
            back = urlsplit(r["Location"])
            r = who.client.get(f"{back.path}?{back.query}")
        finally:  # 처리기는 제 문맥(greenlet)의 DB 연결을 연다 — 끝정리가 DB 를 지우도록 닫는다
            connections.close_all()
        route.fulfill(status=303, headers={"Location": f"{live_server.url}{r['Location']}"})

    page.route(f"{live_server.url}{who.url('settings/')}**", answer)


def test_keyboard_only_mail_panel_at_390px(
    page: Page, live_server: LiveServer, admin: Seat
) -> None:
    page.context.add_cookies(
        [{"name": "sessionid", "value": admin.client.cookies["sessionid"].value,
          "url": live_server.url}]
    )  # fmt: skip
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto(admin.url("settings/flow/"))
    page.wait_for_load_state("load")
    wide = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
    assert wide <= 0, f"가로 스크롤 {wide}px"

    # 어디서 전달을 거는지와 걸렸는지가 받는 주소의 설명으로 읽힌다(#190)
    forward = mail_settings.FORWARD_HINT
    expect(page.get_by_role("group", name="받는 주소")).to_have_accessible_description(
        f"{forward} {mail_settings.NOT_FORWARDED}"
    )
    expect(page.get_by_role("button", name="받는 주소 복사")).to_have_accessible_description(
        forward
    )
    # Reply-To 값 바로 뒤에 왜 보낸 계정과 다른지 한 줄(#195), 390px 에서도 칸 안에
    why = page.get_by_text(mail_settings.REPLY_TO_HINT, exact=True)
    expect(why).to_be_visible()
    reply_to = page.get_by_role("definition").filter(has=why)
    expect(reply_to).to_have_text(re.compile(rf"{mail_settings.REPLY_TO_HINT}$"))
    form = page.get_by_role("form", name="견적 문의 경로·주소")
    expect(form.get_by_role("textbox", name="문의 주소")).to_have_accessible_description(
        "고객이 문의를 보내는 주소"
    )
    expect(form.get_by_role("textbox", name="직원 주소")).to_have_accessible_description(
        "한 줄에 하나 · 이 주소에서 전달한 메일은 고객 칸 없이 건이 됨"
    )
    folder = form.get_by_role("combobox", name="폴더")
    expect(folder).to_be_hidden()  # 자동 전달로 받는 동안
    form.get_by_role("radio", name="자동 전달").focus()
    page.keyboard.press("ArrowDown")
    expect(form.get_by_role("radio", name="연결 메일함")).to_be_focused()
    expect(form.get_by_role("radio", name="연결 메일함")).to_be_checked()
    expect(folder).to_be_visible()  # 고른 자리에서 바로 — 저장 실패를 거치지 않는다(#157)
    page.keyboard.press("Tab")  # 보내기 길이 하나뿐이면 라디오가 아니다(#131-45)
    connection = form.get_by_role("combobox", name="연결")
    expect(connection).to_be_focused()
    expect(connection).to_have_accessible_description("보내기 · 받기")  # 하나뿐인 연결을 골라 둠
    page.keyboard.press("Tab")
    expect(folder).to_be_focused()
    page.keyboard.press("ArrowDown")
    page.keyboard.press("Tab")
    expect(
        form.get_by_role("checkbox", name="받는 사람 칸에 문의 주소가 있는 메일만")
    ).to_be_focused()
    page.keyboard.press("Tab")
    expect(form.get_by_role("textbox", name="문의 주소")).to_be_focused()
    page.keyboard.type("help@example.com")
    page.keyboard.press("Tab")
    expect(form.get_by_role("textbox", name="직원 주소")).to_be_focused()
    page.keyboard.type("kim@example.com")
    page.keyboard.press("Tab")
    expect(form.get_by_role("button", name="저장")).to_be_focused()
    page.keyboard.press("Enter")  # 저장 한 번
    expect(page.locator(".sc-savebar-text")).to_have_text("저장했습니다")
    expect(form.get_by_role("radio", name="연결 메일함")).to_be_checked()  # 저장 뒤 다시 그린 화면
    expect(form.get_by_role("combobox", name="폴더")).to_have_value(INBOX)
    expect(page.get_by_role("group", name="받는 주소")).to_have_accessible_description(
        "연결 메일함으로 받는 동안은 쓰지 않음"
    )
    wide = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
    assert wide <= 0, f"가로 스크롤 {wide}px"

    page.get_by_role("button", name="받는 주소 복사").focus()
    page.keyboard.press("Enter")
    expect(page.locator("[data-say]")).to_have_text("복사했습니다")
    page.evaluate(
        "Object.defineProperty(navigator.clipboard, 'writeText', "
        "{value: () => Promise.reject(new Error('막힘'))})"
    )  # 클립보드를 막으면 복사 실패라고 말한다(#131-4)
    page.keyboard.press("Enter")
    expect(page.locator("[data-say]")).to_contain_text("복사하지 못했습니다")
    # 다시 발급은 위험 구역(구획 맨 아래)에 있다 — 복사 바로 다음 Tab 이 아니다
    danger = page.get_by_role("region", name="받는 주소 다시 발급")
    reissue = danger.get_by_role("button", name="다시 발급")
    for _ in range(12):  # Tab 을 눌러 가다 보면 닿는다(순서는 정하지 않는다)
        if reissue.evaluate("(el) => el === document.activeElement"):
            break
        page.keyboard.press("Tab")
    expect(reissue).to_be_focused()
    page.keyboard.press("Enter")
    dialog = page.get_by_role("dialog", name="받는 주소를 다시 발급할까요?")
    expect(dialog).to_be_visible()
    expect(dialog.get_by_role("button", name="취소")).to_be_focused()
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()


def test_keyboard_focus_stays_after_switch_and_save(
    page: Page, live_server: LiveServer, admin: Seat
) -> None:
    page.context.add_cookies(
        [{"name": "sessionid", "value": admin.client.cookies["sessionid"].value,
          "url": live_server.url}]
    )  # fmt: skip
    page.goto(admin.url("settings/flow/"))
    page.get_by_role("button", name="켜기").focus()
    page.keyboard.press("Enter")  # 문의 주소 없이 켜기 → 오류
    form = page.get_by_role("form", name="견적 문의 경로·주소")
    inquiry = form.get_by_role("textbox", name="문의 주소")
    expect(inquiry).to_be_focused()
    expect(inquiry).to_have_accessible_description("켜려면 문의 주소가 있어야 합니다.")

    page.keyboard.type("help@example.com")
    form.get_by_role("button", name="저장").focus()
    page.keyboard.press("Enter")
    expect(page.locator(".sc-savebar-text")).to_have_text("저장했습니다")
    expect(form.get_by_role("button", name="저장")).to_be_focused()
    # 결과 알림은 초점 받은 자리의 설명으로 읽힌다(#172)
    expect(form.get_by_role("button", name="저장")).to_have_accessible_description("저장했습니다")

    page.get_by_role("button", name="켜기").focus()
    page.keyboard.press("Enter")
    on = f"견적 문의 켰습니다 · {mail_settings.NOT_FORWARDED}"  # 켜기는 막지 않는다(#190)
    expect(page.locator(".sc-savebar-text")).to_have_text(on)
    expect(page.get_by_role("button", name="끄기")).to_be_focused()
    expect(page.get_by_role("button", name="끄기")).to_have_accessible_description(on)


def test_focus_lands_before_script_so_keys_typed_right_away_stay(
    page: Page, live_server: LiveServer, admin: Seat, slow_js: HeldScript
) -> None:
    """초점은 다시 그린 쪽이 보이기 전에 한 번에 옮겨진다 — ax.js 가 늦어도 켜기 오류 바로 뒤 친
    글자가 문의 주소 칸에 남고, 저장 뒤 Shift+Tab 은 저장 단추 자리에서 시작한다(#202)."""
    page.context.add_cookies(
        [{"name": "sessionid", "value": admin.client.cookies["sessionid"].value,
          "url": live_server.url}]
    )  # fmt: skip
    page.goto(admin.url("settings/flow/"))
    slow_js.hold()
    page.get_by_role("button", name="켜기").focus()
    page.keyboard.press("Enter")  # 문의 주소 없이 켜기 → 오류
    form = page.get_by_role("form", name="견적 문의 경로·주소")
    inquiry = form.get_by_role("textbox", name="문의 주소")
    expect(inquiry).to_have_attribute("aria-invalid", "true")  # 오류 쪽이 그려졌다
    # 초점 스크립트는 본문 끝에서 CSS 를 기다려 돈다 — 글이 보여도 초점은 아직일 수 있다.
    expect(inquiry).to_be_focused()  # ax.js 를 붙잡은 채로
    page.keyboard.type("help@example.com")
    slow_js.release()
    expect(inquiry).to_have_value("help@example.com")
    expect(inquiry).to_be_focused()

    slow_js.hold()
    page.keyboard.press("Tab")
    page.keyboard.press("Tab")
    save = form.get_by_role("button", name="저장")
    expect(save).to_be_focused()
    page.keyboard.press("Enter")
    expect(page.locator(".sc-savebar-text")).to_have_text("저장했습니다")
    expect(save).to_be_focused()
    page.keyboard.press("Shift+Tab")
    expect(form.get_by_role("textbox", name="직원 주소")).to_be_focused()
    slow_js.release()
    expect(
        form.get_by_role("textbox", name="직원 주소")
    ).to_be_focused()  # 늦은 스크립트가 덮지 않는다


def test_connection_picked_before_the_script_redraws_folder(
    page: Page, live_server: LiveServer, admin: Seat, slow_js: HeldScript
) -> None:
    gmail = stored(admin, CS.mail, "google")
    page.context.add_cookies(
        [{"name": "sessionid", "value": admin.client.cookies["sessionid"].value,
          "url": live_server.url}]
    )  # fmt: skip
    slow_js.hold()
    page.goto(admin.url("settings/flow/"), wait_until="commit")
    form = page.get_by_role("form", name="견적 문의 경로·주소")
    connection = form.get_by_role("combobox", name="연결")
    connection.select_option(gmail.pk)
    slow_js.release()
    page.wait_for_load_state()
    expect(connection).to_have_accessible_description("보내기")


def test_connection_change_after_save_error_redraws_folder(
    page: Page, live_server: LiveServer, admin: Seat
) -> None:
    """저장 오류(Gmail 을 받는 곳으로) 뒤 연결을 Outlook 으로 바꾸면 그 연결의 폴더 후보·범위가
    바로 보여 저장 한 번으로 끝난다(#168)."""
    gmail = stored(admin, CS.mail, "google")
    page.context.add_cookies(
        [{"name": "sessionid", "value": admin.client.cookies["sessionid"].value,
          "url": live_server.url}]
    )  # fmt: skip
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto(admin.url("settings/flow/"))
    form = page.get_by_role("form", name="견적 문의 경로·주소")
    form.get_by_role("radio", name="연결 메일함").check()
    connection = form.get_by_role("combobox", name="연결")
    connection.select_option(gmail.pk)
    form.get_by_role("textbox", name="문의 주소").fill("help@example.com")
    form.get_by_role("button", name="저장").focus()
    page.keyboard.press("Enter")
    expect(form.get_by_role("radio", name="연결 메일함")).to_be_focused()  # #147 오류 초점
    folder = form.get_by_role("combobox", name="폴더")
    expect(folder).to_be_disabled()
    expect(connection).to_have_accessible_description("보내기")

    connection.focus()
    connection.select_option(line(admin).pk)  # 키보드 화살표와 같은 change
    expect(connection).to_have_accessible_description("보내기 · 받기")
    expect(folder).to_be_enabled()
    page.keyboard.press("Tab")
    expect(folder).to_be_focused()
    folder.select_option(ASK)
    expect(folder).to_have_accessible_description("보낸·임시·정크·지운 편지함은 고를 수 없습니다")
    form.get_by_role("button", name="저장").focus()
    page.keyboard.press("Enter")  # 저장 한 번
    expect(page.locator(".sc-savebar-text")).to_have_text("저장했습니다")
    expect(form.get_by_role("combobox", name="폴더")).to_have_value(ASK)
    wide = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
    assert wide <= 0, f"가로 스크롤 {wide}px"


def test_connection_change_works_when_the_flow_has_a_single_inlet(
    page: Page, live_server: LiveServer, admin: Seat
) -> None:
    """받는 길이 하나뿐이라 라디오가 없어도 연결을 바꾸면 폴더 후보가 다시 그려진다."""
    with with_tenant(admin.tenant):
        FlowDef.objects.create(
            key="one_way", name="한 길 문의", source="mail", target="mail_reply",
            inlets=["mailbox"], outlets=["ours"],
        )  # fmt: skip
        FlowSettings(flow="one_way", enabled=False, mail_route="mailbox").save()
        inbound.issue("one_way")
    gmail = stored(admin, CS.mail, "google")
    page.context.add_cookies(
        [{"name": "sessionid", "value": admin.client.cookies["sessionid"].value,
          "url": live_server.url}]
    )  # fmt: skip
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(admin.url("settings/flow/"))
    form = page.get_by_role("form", name="한 길 문의 경로·주소")
    connection = form.get_by_role("combobox", name="연결")
    folder = form.get_by_role("combobox", name="폴더")
    connection.select_option(gmail.pk)
    expect(folder).to_be_disabled()
    connection.select_option(line(admin).pk)
    expect(folder).to_be_enabled()
    assert errors == []


@pytest.mark.parametrize(
    "got",
    [Outcome("connected", address=CS.mail), Outcome("read_added", address=CS.mail)],
    ids=lambda o: o.done,
)
def test_returned_notice_describes_focus(
    page: Page, live_server: LiveServer, admin: Seat, got: Outcome
) -> None:
    with with_tenant(admin.tenant):
        FlowSettings.objects.filter(flow="quote_mail").update(
            mail_route="mailbox", mailbox_id=line(admin).pk
        )
    page.context.add_cookies(
        [{"name": "sessionid", "value": admin.client.cookies["sessionid"].value,
          "url": live_server.url}]
    )  # fmt: skip
    session = admin.client.session
    session[mailbox_link.OUTCOME_KEY] = {admin.tenant.slug: asdict(got)}
    session.save()
    page.goto(admin.url("settings/flow/?flow=quote_mail"))
    form = page.get_by_role("form", name="견적 문의 경로·주소")
    spot = (
        form.get_by_role("combobox", name="폴더") if got.done == "read_added"
        else page.get_by_role("heading", name="메일 연결")
    )  # fmt: skip
    expect(spot).to_be_focused()
    title = mailbox_page.notice(got).title
    expect(spot).to_have_accessible_description(re.compile("^" + re.escape(title)))


@pytest.mark.parametrize("deny", [False, True], ids=["allow", "deny"])
def test_route_picked_on_screen_survives_adding_read(
    page: Page, live_server: LiveServer, send_only: tuple[Seat, FakeProviders], deny: bool
) -> None:
    """받기 경로를 DB 에 두지 않고 화면에서 「연결 메일함」을 고른 뒤 [받기 권한 더하기] → 허용으로
    돌아오면 그 경로·연결이 남아 폴더 칸에 초점, 결과가 그 설명으로 읽힌다. 거부 뒤는 제목(#187)."""
    who, fakes = send_only
    page.context.add_cookies(
        [{"name": "sessionid", "value": who.client.cookies["sessionid"].value,
          "url": live_server.url}]
    )  # fmt: skip
    _consent(page, live_server, who, fakes, deny=deny)
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto(who.url("settings/flow/"))
    form = page.get_by_role("form", name="견적 문의 경로·주소")
    form.get_by_role("radio", name="자동 전달").focus()
    page.keyboard.press("ArrowDown")
    expect(form.get_by_role("radio", name="연결 메일함")).to_be_checked()
    expect(form.get_by_role("combobox", name="연결")).to_have_accessible_description("보내기")
    read = form.get_by_role("button", name="받기 권한 더하기")
    expect(read).to_be_visible()
    page.keyboard.press("Tab")
    page.keyboard.press("Tab")
    expect(read).to_be_focused()
    page.keyboard.press("Enter")

    form = page.get_by_role("form", name="견적 문의 경로·주소")
    expect(form.get_by_role("radio", name="연결 메일함")).to_be_checked()
    expect(form.get_by_role("combobox", name="연결")).to_have_value(line(who).pk)
    if deny:
        spot = page.get_by_role("heading", name="메일 연결")
        expect(spot).to_be_focused()
        expect(form.get_by_role("button", name="받기 권한 더하기")).to_be_visible()
    else:
        spot = form.get_by_role("combobox", name="폴더")
        expect(spot).to_be_focused()
        expect(spot).to_have_accessible_description(
            re.compile("^" + re.escape(f"받기 권한을 더했습니다: {kit.HELP.mail}"))
        )
        page.keyboard.press("ArrowDown")
        expect(spot).to_have_value(INBOX)
    wide = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
    assert wide <= 0, f"가로 스크롤 {wide}px"


def test_inlet_block_follows_connection_with_gmail_first(
    page: Page, live_server: LiveServer, send_only: tuple[Seat, FakeProviders]
) -> None:
    """Gmail(보내기만)이 먼저, Outlook 이 보내기만으로 연결돼 있으면 Outlook 을 골라 두고 「연결
    메일함」을 고를 수 있다. 연결을 바꾸면 꺼짐·까닭 글이 따라 바뀐다(#188)."""
    who, _ = send_only
    gmail = stored(who, CS.mail, "google")
    with with_tenant(who.tenant):
        first = line(who).connected_at - timedelta(days=1)
        type(gmail).objects.filter(pk=gmail.pk).update(connected_at=first)
    page.context.add_cookies(
        [{"name": "sessionid", "value": who.client.cookies["sessionid"].value,
          "url": live_server.url}]
    )  # fmt: skip
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto(who.url("settings/flow/"))
    form = page.get_by_role("form", name="견적 문의 경로·주소")
    connection = form.get_by_role("combobox", name="연결")
    inlet = form.get_by_role("radio", name="연결 메일함")
    expect(connection).to_have_value(line(who).pk)
    expect(inlet).to_be_enabled()
    expect(inlet).to_have_accessible_name("연결 메일함")

    connection.focus()
    connection.select_option(gmail.pk)  # 키보드 화살표와 같은 change
    expect(inlet).to_be_disabled()
    expect(inlet).to_have_accessible_name(f"연결 메일함 {mail_settings.GMAIL_SEND_ONLY}")
    connection.select_option(line(who).pk)
    expect(inlet).to_be_enabled()
    expect(inlet).to_have_accessible_name("연결 메일함")

    form.get_by_role("radio", name="자동 전달").focus()
    page.keyboard.press("ArrowDown")
    expect(inlet).to_be_focused()
    expect(inlet).to_be_checked()
    for _ in range(2):
        page.keyboard.press("Tab")
    expect(form.get_by_role("button", name="받기 권한 더하기")).to_be_focused()
    wide = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
    assert wide <= 0, f"가로 스크롤 {wide}px"


@pytest.fixture
def unlinked(transactional_db: None) -> Generator[Seat]:
    """메일함 길이 허용됐지만 메일 연결이 하나도 없는 관리자."""
    old = slack_link.use(FakeSlack())
    who = seat("alpha", role="admin")
    with with_tenant(who.tenant):
        FlowDef.objects.create(
            key="quote_mail", name="견적 문의", source="mail", target="mail_reply",
            inlets=["forward", "mailbox"], outlets=["ours", "customer"],
        )  # fmt: skip
        FlowSettings(flow="quote_mail", enabled=False).save()
        inbound.issue("quote_mail")
    yield who
    slack_link.use(old)


@pytest.mark.parametrize("width", [1280, 390])
def test_routes_read_their_meaning_and_blocked_ones_link_to_mail_connection(
    page: Page, live_server: LiveServer, unlinked: Seat, width: int
) -> None:
    """경로마다 뜻이 라디오의 설명, 연결이 없어 꺼진 메일함 길은 이름에 까닭, 경로 칸 설명에
    「메일 연결」 링크와 지금 길로 쓴다는 말 — 키보드로 링크까지 간다(#191)."""
    page.set_viewport_size({"width": width, "height": 844})
    page.context.add_cookies(
        [{"name": "sessionid", "value": unlinked.client.cookies["sessionid"].value,
          "url": live_server.url}]
    )  # fmt: skip
    page.goto(unlinked.url("settings/flow/"))
    form = page.get_by_role("form", name="견적 문의 경로·주소")
    hints = mail_settings.ROUTE_HINTS
    forward = form.get_by_role("radio", name="자동 전달")
    expect(forward).to_be_checked()
    expect(forward).to_have_accessible_description(hints["forward"])
    ours = form.get_by_role("radio", name="서비스 발송 주소")
    expect(ours).to_have_accessible_description(hints["ours"])
    for name, route in (("연결 메일함", "mailbox"), ("연결한 메일 계정", "customer")):
        radio = form.get_by_role("radio", name=name)
        expect(radio).to_be_disabled()
        expect(radio).to_have_accessible_name(f"{name} {mail_settings.NO_CONNECTION}")
        expect(radio).to_have_accessible_description(hints[route])
    inlets = form.get_by_role("group", name="받기 경로")
    expect(inlets).to_have_accessible_description(re.compile("연결 없이 지금 길로 받고 보냅니다"))
    forward.focus()
    page.keyboard.press("Tab")
    link = inlets.get_by_role("link", name="메일 연결")
    expect(link).to_be_focused()
    expect(link).to_have_attribute("href", unlinked.url("settings/mailbox/"))
    wide = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
    assert wide <= 0, f"가로 스크롤 {wide}px"
