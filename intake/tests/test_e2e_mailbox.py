"""메일 연결 화면 e2e: 키보드만으로 연결 끊기 확인 창, 390px 주소 줄바꿈, 돌아온 결과 초점(#103),
끊은 뒤 결과 알림은 초점 받은 제목의 설명으로 읽힌다(#172). 연결·받기 권한 더하기·다시 연결·실패로
돌아온 결과도 같다(#179)."""

from __future__ import annotations

from collections.abc import Generator
from dataclasses import asdict

import pytest
from playwright.sync_api import Page, expect
from pytest_django.live_server_helper import LiveServer
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.mailbox.fake_server import FakeServer
from sandcorp_kit.mailbox.models import MailConnection

from accounts.testing import Seat, seat
from intake import mailbox_link, mailbox_page
from intake.mailbox_link import Outcome
from intake.tests.mailbox_kit import HELP, providers, stored
from intake.tests.test_mailbox_in import KEY
from intake.tests.test_mailbox_reply import _confirm, _ready, server  # noqa: F401 — 고정물

pytestmark = [pytest.mark.e2e, pytest.mark.timeout(3, func_only=True)]

LONG = "customer-support.inquiries-and-orders@hanbit-trading-company.example.com"


@pytest.fixture
def admin(transactional_db: None) -> Generator[Seat]:
    with providers():
        who = seat("alpha", role="admin")
        stored(who, LONG, status="needs_reconnect", reason="invalid_grant")
        stored(who, "cs@hanbit.example.com", "google")
        yield who


def test_keyboard_disconnect_at_390px(page: Page, live_server: LiveServer, admin: Seat) -> None:
    page.context.add_cookies(
        [{"name": "sessionid", "value": admin.client.cookies["sessionid"].value,
          "url": live_server.url}]
    )  # fmt: skip
    page.set_viewport_size({"width": 390, "height": 844})
    consent = "https://login.example.test/adminconsent?client_id=x"
    session = admin.client.session  # 키트 콜백에서 돌아온 결과
    session[mailbox_link.OUTCOME_KEY] = {  # 테넌트 slug → 결과(키트 콜백 `back` 이 남기는 모양)
        admin.tenant.slug: asdict(
            Outcome("failed", failure="admin_consent_required", consent_url=consent)
        )
    }
    session.save()
    page.goto(admin.url("settings/mailbox/"))
    expect(page.get_by_role("heading", name="연결 2")).to_be_focused()
    expect(
        page.get_by_role("alert").filter(has_text="회사 관리자 승인이 필요합니다")
    ).to_be_visible()  # 끊긴 연결이 있어 끊김 띠(#198)도 함께 뜬다
    wide = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
    assert wide <= 0, f"가로 스크롤 {wide}px"

    page.get_by_role("button", name="관리자 동의 주소 복사").focus()
    page.keyboard.press("Enter")
    expect(page.locator("[data-say]")).to_have_text("복사했습니다")

    page.get_by_role("button", name=f"{LONG} 다시 연결").focus()
    page.keyboard.press("Tab")
    cut = page.get_by_role("button", name=f"{LONG} 연결 끊기")
    expect(cut).to_be_focused()
    page.keyboard.press("Enter")
    dialog = page.get_by_role("dialog", name=f"{LONG} 연결을 끊을까요?")
    expect(dialog).to_be_visible()
    expect(dialog.get_by_role("button", name="취소")).to_be_focused()
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()

    cut.focus()
    page.keyboard.press("Enter")
    page.keyboard.press("Tab")
    expect(dialog.get_by_role("button", name="연결 끊기")).to_be_focused()
    page.keyboard.press("Enter")
    heading = page.get_by_role("heading", name="연결 1")
    expect(heading).to_be_focused()
    expect(heading).to_have_accessible_description(f"연결을 끊었습니다: {LONG}.")  # #172
    with with_tenant(admin.tenant):
        assert MailConnection.objects.get(address=LONG).status == "disconnected"


@pytest.mark.parametrize(
    "got",
    [
        Outcome("connected", address="cs@hanbit.example.com"),
        Outcome("read_added", address="cs@hanbit.example.com"),
        Outcome("reconnected", address=LONG),
        Outcome("failed", failure="admin_consent_required",
                consent_url="https://login.example.test/adminconsent?client_id=x"),
    ],
    ids=lambda o: o.done,
)  # fmt: skip
def test_returned_notice_describes_focus(
    page: Page, live_server: LiveServer, admin: Seat, got: Outcome
) -> None:
    page.context.add_cookies(
        [{"name": "sessionid", "value": admin.client.cookies["sessionid"].value,
          "url": live_server.url}]
    )  # fmt: skip
    session = admin.client.session
    session[mailbox_link.OUTCOME_KEY] = {admin.tenant.slug: asdict(got)}
    session.save()
    page.goto(admin.url("settings/mailbox/"))
    heading = page.get_by_role("heading", name="연결 2")
    expect(heading).to_be_focused()
    n = mailbox_page.notice(got)
    expect(heading).to_have_accessible_description(f"{n.title} {n.text}".strip())


@pytest.fixture
def held(transactional_db: None, server: FakeServer) -> Generator[Seat]:  # noqa: F811
    """그 연결로 나갈 대기 답장 하나가 있는 채 끊긴(다시 연결 필요) 연결."""
    who = seat("alpha", role="admin")
    line, m = _ready(who, server.fakes)
    _confirm(who, m)
    with with_tenant(who.tenant):
        MailConnection.objects.filter(pk=line.pk).update(
            status="needs_reconnect", reason="invalid_grant"
        )
    yield who


def test_keyboard_waiting_count_links_to_reply_status_at_390px(
    page: Page, live_server: LiveServer, held: Seat
) -> None:
    """끊김 카드·끊기 확인 창의 대기 답장 수, 카드의 수에서 키보드로 답장 상태 화면으로(#204)."""
    page.context.add_cookies(
        [{"name": "sessionid", "value": held.client.cookies["sessionid"].value,
          "url": live_server.url}]
    )  # fmt: skip
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto(held.url("settings/mailbox/"))
    wide = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
    assert wide <= 0, f"가로 스크롤 {wide}px"
    page.get_by_role("button", name=f"{HELP.mail} 연결 끊기").focus()
    page.keyboard.press("Enter")
    dialog = page.get_by_role("dialog", name=f"{HELP.mail} 연결을 끊을까요?")
    expect(dialog).to_contain_text("대기 답장 1통은 보내지 않고 실패로 남깁니다.")
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()

    link = page.get_by_role("link", name="대기 답장 1통")
    for _ in range(
        3
    ):  # 창을 닫으면 끊기 단추로 돌아온다 — 앞으로 다시 연결 · 업무 설정 링크 · 대기 답장 수
        page.keyboard.press("Shift+Tab")
    expect(link).to_be_focused()
    page.keyboard.press("Enter")
    expect(page).to_have_url(f"{live_server.url}{held.url(f'w/{KEY}/writes/')}")
