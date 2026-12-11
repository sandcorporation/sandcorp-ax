"""재답장 건 e2e: 「앞서 받은 문의 건 보기」를 키보드로 따라가면 확인한 앞 건의
문의 원문과 보낸 답장을 읽는다 — 데스크톱·390px(#183)."""

from __future__ import annotations

import re
from collections.abc import Generator

import pytest
from playwright.sync_api import Page, expect
from pytest_django.live_server_helper import LiveServer
from sandcorp_kit.core.context import with_tenant

from accounts.testing import Seat, seat
from connector.tests.test_reply_mail import ANSWER, _case, _confirm, _work
from intake.models import FlowDef, FlowSettings, Message
from intake.tests.test_mail_in import FIELDS, KEY, _inquiry, _mail, _post, _staff
from mailgate import inbound

pytestmark = [pytest.mark.e2e, pytest.mark.timeout(3, func_only=True)]


@pytest.fixture
def replied(transactional_db: None) -> Generator[tuple[Seat, Message]]:
    """첫 문의를 확인해 답장이 나간 뒤 고객이 다시 쓴 건 — (직원, 재답장 건)."""
    who = seat("alpha")
    with with_tenant(who.tenant):
        FlowDef.objects.create(
            key=KEY, name="견적 문의", source="mail", target="mail_reply", fields=FIELDS
        )
        FlowSettings.objects.create(
            flow=KEY, inquiry_address=_inquiry(who), staff_addresses=[_staff(who)]
        )
        inbound.issue(KEY)
    first = _case(who, from_name="김고객", message_id="<first@example.com>")
    _confirm(who, first)
    _work()
    again = _mail(who, subject="Re: 견적 문의드립니다", in_reply_to="<first@example.com>")
    assert _post(again) == 200
    with with_tenant(who.tenant):
        after = Message.objects.exclude(pk=first.pk).get()
    yield who, after


@pytest.mark.parametrize("width", [1280, 390])
def test_keyboard_follows_previous_link_to_confirmed_case(
    page: Page, live_server: LiveServer, replied: tuple[Seat, Message], width: int
) -> None:
    who, after = replied
    page.set_viewport_size({"width": width, "height": 844})
    page.context.add_cookies(
        [{"name": "sessionid", "value": who.client.cookies["sessionid"].value,
          "url": live_server.url}]
    )  # fmt: skip
    page.goto(who.url(f"w/{KEY}/") + f"?m={after.pk}")
    page.get_by_role("link", name="앞서 받은 문의 건 보기").focus()
    page.keyboard.press("Enter")
    expect(page.get_by_role("heading", level=1, name="1번 김고객")).to_be_visible()
    expect(page.get_by_role("figure", name="원문")).to_contain_text("상토 20포 견적 부탁드립니다.")
    sent = page.get_by_role("figure", name=re.compile("보낸 답장"))
    expect(sent).to_contain_text(ANSWER)
    expect(sent).to_contain_text("Re: 견적 문의드립니다")
    assert page.evaluate("document.documentElement.scrollWidth") <= width
    # 막다른 곳이 아니다 — 따라온 재답장 건으로, 위치 줄의 업무는 확인할 건으로(#193).
    crumb = page.get_by_role("navigation", name="위치").get_by_role("link", name="견적 문의")
    expect(crumb).to_have_attribute("href", who.url(f"w/{KEY}/"))
    page.get_by_role("link", name="이어서 받은 문의 건 보기").focus()
    page.keyboard.press("Enter")
    expect(page).to_have_url(re.compile(f"m={after.pk}"))
    expect(page.get_by_role("link", name="앞서 받은 문의 건 보기")).to_be_visible()
