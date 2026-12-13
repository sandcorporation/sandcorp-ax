"""새 초안 카드: 품목 찾기·물음의 보기를 키보드로 고르고 390px 에서 확인한다(#442)."""

from __future__ import annotations

import pytest
from playwright.sync_api import Page, expect
from pytest_django.live_server_helper import LiveServer
from sandcorp_kit.core.context import with_tenant

from accounts.testing import seat
from orders import draft as drafting
from orders.models import OrderLine
from orders.tests.test_card_draft import read_draft, seed
from orders.tests.test_e2e_stale_card import _open

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.timeout(3, func_only=True),
    pytest.mark.usefixtures("recorded_drafts"),
]


def asking() -> drafting.Draft:
    """표시 하나, 품목 물음 하나, 쓰이지 않은 원문 하나."""
    line = drafting.Line(
        raw="비료",
        item="비료",
        qty=2,
        unit="포",
        item_cands=["F01", "F02"],
        item_reason="맞는 품목이 여럿",
        evidence={"code": [drafting.Source(2, "비료")]},
        questions=[
            drafting.Question("code", "어느 비료인가요?", ["F01", "F02"], "어느 것 드릴까요?")
        ],
    )
    marked = read_draft().lines[0]
    unused = [drafting.Unused(3, "석회도 볼게요", "모름")]
    return read_draft(lines=[marked, line], unused=unused)


def test_a_question_is_answered_by_keyboard_on_a_narrow_screen(
    page: Page, live_server: LiveServer, transactional_db: None
) -> None:
    who = seat("alpha")
    m = seed(who, asking(), "천기봉입니다\n복합 열포, 비료 두포 내일\n석회도 볼게요")
    page.set_viewport_size({"width": 390, "height": 844})
    _open(page, live_server, who, m)
    line = page.get_by_role("group", name="품목 2", exact=True)
    item = line.get_by_role("combobox", name="품목")

    find = line.get_by_role("searchbox", name="2번 줄 찾기")
    find.fill("가축분")
    find.press("Enter")  # 확인이 아니라 첫 결과를 고른다
    expect(item).to_have_value("F03")
    line.get_by_role("button", name="들찬 NK").press("Enter")
    expect(item).to_have_value("F02")
    assert page.evaluate("document.documentElement.scrollWidth") <= 390

    page.get_by_role("button", name="확인", exact=True).press("Enter")
    expect(page.get_by_text("확인했습니다")).to_be_visible()
    with with_tenant(who.tenant):
        assert sorted(x.code for x in OrderLine.objects.all()) == ["F01", "F02"]
