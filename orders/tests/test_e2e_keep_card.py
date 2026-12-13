"""다른 화면에 다녀와도 고치던 값이 남는다(#422). 남으면 안 되는 때는 버린다."""

from __future__ import annotations

import re

import pytest
from playwright.sync_api import Page, expect
from pytest_django.live_server_helper import LiveServer
from sandcorp_kit.core.context import with_tenant

from accounts.testing import seat
from orders.models import OrderLine
from orders.tests.test_customers import HEAD, PHONED, _card, _load, _paste
from orders.tests.test_e2e_stale_card import _open
from orders.tests.test_stale_card import _press

pytestmark = [pytest.mark.e2e, pytest.mark.timeout(3, func_only=True)]

# 동명 거래처(김영수 둘)의 두 줄 주문 — 고르고, 줄을 빼고, 비고를 적는다.
TWIN = HEAD + "[김영수] [오전 9:00] 점적 4롤\n석회고토 3포"
NOTE = "후문에 내려 주세요"
KEPT = "저장하지 않은 값"
LOST = "그 사이 바뀌어"
STORED = "Object.keys(sessionStorage).filter((k) => k.startsWith('ax-keep:')).length"


@pytest.mark.parametrize("width", [1280, 390])
def test_picked_values_stay_after_looking_at_other_screens(
    page: Page, live_server: LiveServer, transactional_db: None, width: int
) -> None:
    who = seat("alpha")
    _load(who)
    (m, _) = _paste(who, TWIN + "\n" + PHONED.removeprefix(HEAD))
    page.set_viewport_size({"width": width, "height": 844})
    _open(page, live_server, who, m)
    page.get_by_role("radio", name=re.compile("010-0000-1012")).check()
    page.get_by_role("checkbox", name="2줄 빼기").check()
    page.get_by_label("수량").first.fill("7")
    page.get_by_label("배송일", exact=True).fill("2026-04-20")
    page.get_by_label("비고").fill(NOTE)

    page.get_by_role("link", name=re.compile("^2번 ")).click()
    expect(page.get_by_role("heading", name=re.compile("2번"))).to_be_visible()
    page.goto(who.url("prices/"))
    page.goto(who.url(f"?m={m.pk}"))

    expect(page.get_by_text(KEPT)).to_be_visible()
    expect(page.get_by_role("radio", name=re.compile("010-0000-1012"))).to_be_checked()
    expect(page.get_by_role("checkbox", name="2줄 빼기")).to_be_checked()
    expect(page.get_by_label("수량").first).to_have_value("7")
    expect(page.get_by_label("비고")).to_have_value(NOTE)
    page.locator('button[value="confirm"]').click()
    expect(page.get_by_text("확인했습니다")).to_be_visible()
    with with_tenant(who.tenant):
        [line] = OrderLine.objects.all()
    assert (line.customer_code, int(line.qty), str(line.delivery_on)) == ("C012", 7, "2026-04-20")
    assert NOTE in line.note
    assert page.evaluate(STORED) == 0


def test_kept_values_are_dropped_after_another_edit_a_new_login_or_logout(
    page: Page, live_server: LiveServer, transactional_db: None
) -> None:
    who = seat("alpha")
    other = seat("alpha", email="second@example.test")
    _load(who)
    (m,) = _paste(who, TWIN)
    _open(page, live_server, who, m)
    page.evaluate(  # 같은 로그인에서 다른 회사로 건너왔을 때 남아 있던 것
        "sessionStorage.setItem(`ax-keep:${document.querySelector('script[data-mark]').dataset.mark}"
        ":beta:1`, '{}')"
    )
    page.get_by_label("비고").fill(NOTE)
    page.goto(who.url("prices/"))
    assert page.evaluate(STORED) == 1
    assert _press(other, m, _card(other, m) | {"note": "뒷문"}, "hold").status_code == 303

    page.goto(who.url(f"?m={m.pk}"))

    expect(page.get_by_text(LOST)).to_be_visible()
    expect(page.get_by_label("비고")).to_have_value("뒷문")
    page.get_by_label("비고").fill(NOTE)
    assert page.evaluate(STORED) == 1
    other.client.cookies.clear()
    other.client.force_login(other.user)
    _open(page, live_server, other, m)  # 같은 탭에 다른 사람
    expect(page.get_by_label("비고")).to_have_value("뒷문")
    assert page.evaluate(STORED) == 0
    page.get_by_label("비고").fill(NOTE)
    page.get_by_role("group", name="계정").or_(page.locator(".ax-acct-btn")).first.click()
    page.get_by_role("button", name="로그아웃").first.click()
    expect(page.get_by_label("비고")).to_have_count(0)
    page.goto(f"{live_server.url}/healthz")
    assert page.evaluate(STORED) == 0
