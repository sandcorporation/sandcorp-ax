"""열어 둔 확인 카드: 뒤로 가기(#388), 그 사이 들어온 거래처 사본(#385)."""

from __future__ import annotations

import pytest
from playwright.sync_api import Page, expect
from pytest_django.live_server_helper import LiveServer
from sandcorp_kit.core.context import with_tenant

from accounts.testing import Seat, seat
from intake.models import Message
from orders.models import OrderLine
from orders.tests.test_customers import PHONED, _load, _paste, _step
from orders.tests.test_ledger_writes import NEW_ROW, _copy, _ready, _report

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.timeout(3, func_only=True),
    pytest.mark.usefixtures("recorded_drafts"),
]


def _open(page: Page, live_server: LiveServer, who: Seat, m: Message) -> None:
    session = who.client.cookies["sessionid"].value
    page.context.add_cookies([{"name": "sessionid", "value": session, "url": live_server.url}])
    page.goto(who.url(f"?m={m.pk}"))


def test_back_after_dropping_a_line_keeps_the_item_of_the_line_left(
    page: Page, live_server: LiveServer, transactional_db: None
) -> None:
    who = seat("alpha")
    _load(who)
    (m,) = _paste(who, PHONED + "\n석회고토 3포")
    _open(page, live_server, who, m)
    page.get_by_role("checkbox", name="1줄 빼기").check()
    page.get_by_role("button", name="선우길과 같음").click()
    expect(page.get_by_text("맞춤 끝")).to_be_visible()

    page.go_back()
    page.locator('button[value="confirm"]').click()

    expect(page.get_by_text("확인했습니다")).to_be_visible()
    with with_tenant(who.tenant):
        [line] = OrderLine.objects.all()
    assert (line.code, int(line.qty)) == ("F04", 3)


def test_a_customer_copy_arriving_while_editing_keeps_the_edits(
    page: Page, live_server: LiveServer, transactional_db: None
) -> None:
    who = seat("alpha")
    _ready(who)
    (m,) = _paste(who)
    assert _step(who, m, "new").status_code == 303
    assert _step(who, m, "write", **NEW_ROW).status_code == 303
    _open(page, live_server, who, m)
    page.get_by_label("수량").fill("77")
    _report(who, "done")
    _copy(who, "C100")

    page.locator('button[value="confirm"]').click()

    expect(page.get_by_text("확인했습니다")).to_be_visible()
    with with_tenant(who.tenant):
        [line] = OrderLine.objects.all()
    assert (line.customer_code, int(line.qty)) == ("C100", 77)
