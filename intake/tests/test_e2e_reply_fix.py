"""답장 상태 e2e: 반송된 답장의 「주소 고쳐 다시 보내기」를 키보드로 열면 초점이 주소 칸, Esc 로
그만두면 연 단추로 돌아온다(#130)."""

from __future__ import annotations

from collections.abc import Generator

import pytest
from playwright.sync_api import Page, expect
from pytest_django.live_server_helper import LiveServer
from sandcorp_kit.core.context import with_tenant

from accounts.testing import Seat, seat
from connector.tests.test_reply_failures import _delivery, _work
from connector.tests.test_reply_mail import _case, _confirm, _write
from intake.models import FlowDef, FlowSettings
from intake.tests.test_mail_in import FIELDS, KEY, _inquiry, _staff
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
    opener = page.get_by_role("link", name="김고객 답장 주소 고쳐 다시 보내기")
    opener.focus()
    page.keyboard.press("Enter")
    expect(page.get_by_role("textbox", name="받는 이 주소")).to_be_focused()
    page.keyboard.press("Escape")
    expect(page.get_by_role("link", name="김고객 답장 주소 고쳐 다시 보내기")).to_be_focused()
