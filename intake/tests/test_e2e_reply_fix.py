"""답장 상태 e2e: 반송된 답장의 「주소 고쳐 다시 보내기」를 키보드로 열면 초점이 주소 칸, Esc 로
그만두면 연 단추로 돌아온다(#130). 초점 자리가 없는 결과는 알림 자체로(#172)."""

from __future__ import annotations

import re
from collections.abc import Generator

import pytest
from playwright.sync_api import Page, expect
from pytest_django.live_server_helper import LiveServer
from sandcorp_kit.core.context import with_tenant

from accounts.testing import Seat, seat
from connector.tests.test_reply_failures import _delivery, _work
from connector.tests.test_reply_mail import _case, _confirm, _write
from intake.models import FlowDef, FlowSettings
from intake.tests.test_mail_in import CUSTOMER, FIELDS, KEY, _inquiry, _staff
from mailgate import inbound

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


def test_result_without_spot_focuses_the_notice(
    page: Page, live_server: LiveServer, bounced: Seat
) -> None:
    """화면이 초점 자리를 정하지 않은 동작(직접 보냄 표시) 뒤엔 결과 알림 자체로 — 문서 처음이
    아니다(#172)."""
    page.context.add_cookies(
        [{"name": "sessionid", "value": bounced.client.cookies["sessionid"].value,
          "url": live_server.url}]
    )  # fmt: skip
    page.goto(bounced.url(f"w/{KEY}/writes/"))
    page.get_by_role("button", name=f"{CUSTOMER} 답장 직접 보냄으로 표시").focus()
    page.keyboard.press("Enter")
    notice = page.get_by_role("status", name=re.compile("김고객 직접 보냄으로 표시했습니다"))
    expect(notice).to_be_focused()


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
