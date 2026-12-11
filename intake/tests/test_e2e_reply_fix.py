"""답장 상태 e2e: 반송된 답장의 「주소 고쳐 다시 보내기」를 키보드로 열면 초점이 주소 칸, Esc 로
그만두면 연 단추로 돌아온다(#130). 고쳐 보낸 결과·거절은 그 줄·그 칸에서 읽힌다(#193)."""

from __future__ import annotations

import re
from collections.abc import Generator

import pytest
from playwright.sync_api import Page, expect
from pytest_django.live_server_helper import LiveServer
from sandcorp_kit.core.context import with_tenant

from accounts.testing import Seat, seat
from conftest import HeldScript
from connector.tests.test_reply_failures import NEW, _delivery, _work
from connector.tests.test_reply_mail import _case, _confirm, _write
from intake.models import FlowDef, FlowSettings
from intake.tests.test_mail_in import CUSTOMER, FIELDS, KEY, _inquiry, _staff
from mailgate import inbound
from mailgate.models import FakeFault

AT = r"(\d+월 \d+일 )?\d\d:\d\d"  # 줄의 때 — 오늘이 아니면 날짜가 붙는다
pytestmark = [pytest.mark.e2e, pytest.mark.timeout(3, func_only=True)]


@pytest.fixture
def bounced(transactional_db: None) -> Generator[Seat]:
    who = seat("alpha")
    with with_tenant(who.tenant):
        FlowDef.objects.create(
            key=KEY, name="견적 문의", source="mail", target="mail_reply", fields=FIELDS
        )
        FlowSettings.objects.create(
            flow=KEY, inquiry_address=_inquiry(who), staff_addresses=[_staff(who)]
        )
        inbound.issue(KEY)
    _confirm(who, _case(who, from_name="김고객"))
    _work()
    assert _delivery(f"<{_write(who).reply.message_id}>") == 200
    assert _write(who).status == "bounced"
    yield who


def test_keyboard_fix_address_focus_and_escape_back(
    page: Page, live_server: LiveServer, bounced: Seat
) -> None:
    page.context.add_cookies(
        [{"name": "sessionid", "value": bounced.client.cookies["sessionid"].value,
          "url": live_server.url}]
    )  # fmt: skip
    page.goto(bounced.url(f"w/{KEY}/writes/"))
    opener = page.get_by_role("link", name=f"{CUSTOMER} 답장 주소 고쳐 다시 보내기")
    opener.focus()
    page.keyboard.press("Enter")
    expect(page.get_by_role("textbox", name="받는 이 주소")).to_be_focused()
    page.keyboard.press("Escape")
    expect(page.get_by_role("link", name=f"{CUSTOMER} 답장 주소 고쳐 다시 보내기")).to_be_focused()


@pytest.fixture
def rejected(transactional_db: None) -> Generator[Seat]:
    """메일 서비스가 받지 않아(Rejected) 실패한 답장 하나."""
    who = seat("alpha")
    with with_tenant(who.tenant):
        FlowDef.objects.create(
            key=KEY, name="견적 문의", source="mail", target="mail_reply", fields=FIELDS
        )
        FlowSettings.objects.create(
            flow=KEY, inquiry_address=_inquiry(who), staff_addresses=[_staff(who)]
        )
        inbound.issue(KEY)
    _confirm(who, _case(who, from_name="김고객"))
    FakeFault.objects.create(kind="rejected")
    _work()
    assert (_write(who).status, _write(who).reply.rejected) == ("failed", True)
    yield who


def _fix_by_keyboard(page: Page, live_server: LiveServer, who: Seat, width: int, why: str) -> None:
    """고치지 않은 주소로 보내면 칸이 열린 채 칸 오류(`why`)가 칸의 설명, 초점은 그 칸 — 문서
    처음이 아니다. 고친 주소로 보내면 초점은 그 줄 제목(받는 이), 결과 알림이 그 설명."""
    page.set_viewport_size({"width": width, "height": 844})
    page.context.add_cookies(
        [{"name": "sessionid", "value": who.client.cookies["sessionid"].value,
          "url": live_server.url}]
    )  # fmt: skip
    page.goto(who.url(f"w/{KEY}/writes/"))
    page.get_by_role("link", name=f"{CUSTOMER} 답장 주소 고쳐 다시 보내기").focus()
    page.keyboard.press("Enter")
    field = page.get_by_role("textbox", name="받는 이 주소")
    expect(field).to_be_focused()
    page.keyboard.press("Enter")  # 고치지 않은 주소 그대로
    expect(field).to_be_focused()
    expect(field).to_have_accessible_description(re.compile(why))
    field.fill(NEW)
    page.keyboard.press("Enter")
    row = page.get_by_text(f"받는 이 {NEW}", exact=True)
    expect(row).to_be_focused()
    expect(row).to_have_accessible_description(
        re.compile(f"{NEW} 답장을 보낼 차례에 다시 넣었습니다")
    )
    assert page.evaluate("document.documentElement.scrollWidth") <= width


@pytest.mark.parametrize("width", [1280, 390])
def test_keyboard_fix_refused_keeps_field_then_result_describes_row(
    page: Page, live_server: LiveServer, bounced: Seat, width: int
) -> None:
    """반송 줄(#193): 막힌 주소 그대로면 칸 오류, 고친 주소면 그 줄로."""
    _fix_by_keyboard(page, live_server, bounced, width, "막힌 주소")


@pytest.mark.parametrize("width", [1280, 390])
def test_rejected_row_fixes_address_like_bounce(
    page: Page, live_server: LiveServer, rejected: Seat, width: int
) -> None:
    """받지 않아 실패한 줄에도 이유와 [주소 고쳐 다시 보내기][직접 보냄], 같은 주소는 칸 오류로
    막힌다(#194)."""
    page.context.add_cookies(
        [{"name": "sessionid", "value": rejected.client.cookies["sessionid"].value,
          "url": live_server.url}]
    )  # fmt: skip
    page.goto(rejected.url(f"w/{KEY}/writes/"))
    expect(page.get_by_text("받는 이 주소를 받지 않음")).to_be_visible()
    expect(page.get_by_role("button", name=f"{CUSTOMER} 답장 직접 보냄으로 표시")).to_be_visible()
    _fix_by_keyboard(page, live_server, rejected, width, "받지 않은 주소")


def test_fix_on_a_row_already_handled_focuses_the_notice(
    page: Page, live_server: LiveServer, bounced: Seat
) -> None:
    """칸을 연 사이 다른 데서 직접 보냄으로 닫았으면 거절 알림이 보이고 초점이 거기로(#206)."""
    page.context.add_cookies(
        [{"name": "sessionid", "value": bounced.client.cookies["sessionid"].value,
          "url": live_server.url}]
    )  # fmt: skip
    page.goto(bounced.url(f"w/{KEY}/writes/"))
    page.get_by_role("link", name=f"{CUSTOMER} 답장 주소 고쳐 다시 보내기").click()
    field = page.get_by_role("textbox", name="받는 이 주소")
    field.fill(NEW)
    url = bounced.url(f"m/{_write(bounced).message_id}/")
    # follow — 다른 탭처럼 그쪽 결과 알림까지 읽고 지나간다.
    assert bounced.client.post(url, {"action": "reply_mark"}, follow=True).status_code == 200
    field.press("Enter")
    alert = page.get_by_role("alert").filter(has_text="이미 직접 보냄으로 처리한 답장입니다.")
    expect(alert).to_be_focused()


def test_mark_sent_focuses_row_with_result_as_description(
    page: Page, live_server: LiveServer, bounced: Seat
) -> None:
    """직접 보냄 표시 뒤 초점은 그 줄 제목, 결과 알림은 그 설명(#193 — 문서 처음이 아니다)."""
    page.context.add_cookies(
        [{"name": "sessionid", "value": bounced.client.cookies["sessionid"].value,
          "url": live_server.url}]
    )  # fmt: skip
    page.goto(bounced.url(f"w/{KEY}/writes/"))
    page.get_by_role("button", name=f"{CUSTOMER} 답장 직접 보냄으로 표시").focus()
    page.keyboard.press("Enter")
    row = page.get_by_text(f"받는 이 {CUSTOMER}", exact=True)
    expect(row).to_be_focused()
    # 결과 알림 뒤로 그 줄의 확인한 때·나간 때가 이어 읽힌다(#196)
    expect(row).to_have_accessible_description(
        re.compile(
            rf"{re.escape(CUSTOMER)} 직접 보냄으로 표시했습니다\. 확인 {AT} .+ · 직접 보냄 {AT}$"
        )
    )


@pytest.fixture
def two(transactional_db: None) -> Generator[Seat]:
    who = seat("alpha")
    with with_tenant(who.tenant):
        FlowDef.objects.create(
            key=KEY, name="견적 문의", source="mail", target="mail_reply", fields=FIELDS
        )
        FlowSettings.objects.create(
            flow=KEY, enabled=True, inquiry_address=_inquiry(who), staff_addresses=[_staff(who)]
        )
        inbound.issue(KEY)
    _case(who, from_name="김고객")
    _case(who, from_name="박고객")
    yield who


def test_confirm_focuses_next_draft_with_result_as_description(
    page: Page, live_server: LiveServer, two: Seat
) -> None:
    """답장 확인 뒤 초점은 다음 초안 제목, 결과 알림은 그 제목의 설명으로 읽힌다(#172)."""
    page.context.add_cookies(
        [{"name": "sessionid", "value": two.client.cookies["sessionid"].value,
          "url": live_server.url}]
    )  # fmt: skip
    page.goto(two.url(f"w/{KEY}/"))
    page.get_by_role("combobox", name="분류").select_option("견적")
    page.get_by_role("textbox", name="답장 초안").fill("견적서를 보내 드리겠습니다.")
    page.get_by_role("button", name="확인", exact=True).focus()
    page.keyboard.press("Enter")
    heading = page.get_by_role("heading", name=re.compile("박고객"))
    expect(heading).to_be_focused()
    expect(heading).to_have_accessible_description(
        re.compile("김고객 확인해 답장을 보낼 차례에 넣었습니다")
    )


def test_focus_set_before_script_after_open_confirm_and_resend(
    page: Page, live_server: LiveServer, two: Seat, slow_js: HeldScript
) -> None:
    """ax.js 가 늦게 와도(실제 브라우저는 이동마다 다시 확인) 목록에서 연 건·확인 뒤 초점은
    그린 즉시 그 자리 — 문서 처음이 아니고, 늦게 온 스크립트가 덮지 않는다(#202)."""
    page.context.add_cookies(
        [{"name": "sessionid", "value": two.client.cookies["sessionid"].value,
          "url": live_server.url}]
    )  # fmt: skip
    page.goto(two.url(f"w/{KEY}/"))
    slow_js.hold()
    page.get_by_role("link", name=re.compile("박고객")).focus()
    page.keyboard.press("Enter")  # 목록에서 건 열기
    expect(page.get_by_role("heading", name=re.compile("박고객"))).to_be_focused()
    page.get_by_role("combobox", name="분류").select_option("견적")
    page.get_by_role("textbox", name="답장 초안").fill("견적서를 보내 드리겠습니다.")
    page.get_by_role("button", name="확인", exact=True).focus()
    page.keyboard.press("Enter")
    heading = page.get_by_role("heading", name=re.compile("김고객"))
    expect(heading).to_be_focused()
    expect(heading).to_have_accessible_description(
        re.compile("박고객 확인해 답장을 보낼 차례에 넣었습니다")
    )
    slow_js.release()
    expect(heading).to_be_focused()


def test_resend_focus_set_before_script(
    page: Page, live_server: LiveServer, bounced: Seat, slow_js: HeldScript
) -> None:
    """다시 보내기 뒤 초점은 ax.js 를 기다리지 않고 그 줄 제목(#202)."""
    page.context.add_cookies(
        [{"name": "sessionid", "value": bounced.client.cookies["sessionid"].value,
          "url": live_server.url}]
    )  # fmt: skip
    page.goto(bounced.url(f"w/{KEY}/writes/"))
    slow_js.hold()
    page.get_by_role("link", name=f"{CUSTOMER} 답장 주소 고쳐 다시 보내기").focus()
    page.keyboard.press("Enter")
    field = page.get_by_role("textbox", name="받는 이 주소")
    expect(field).to_be_focused()
    field.fill(NEW)
    page.keyboard.press("Enter")
    row = page.get_by_text(f"받는 이 {NEW}", exact=True)
    expect(row).to_be_focused()
    slow_js.release()
