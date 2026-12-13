"""390px 배차표: 동명 구분은 이름 아래 줄로 접혀 표가 가로로 넓어지지 않는다(#424)."""

from __future__ import annotations

import pytest
from playwright.sync_api import Page, expect
from pytest_django.live_server_helper import LiveServer

from accounts.testing import seat
from orders.tests.test_customers import HEAD, _card, _load, _paste
from orders.tests.test_e2e_stale_card import _open
from orders.tests.test_stale_card import _press

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.timeout(3, func_only=True),
    pytest.mark.usefixtures("recorded_drafts"),
]

WIDTHS = "(t) => [t.scrollWidth, t.parentElement.clientWidth]"


def test_same_names_fit_the_narrow_board(
    page: Page, live_server: LiveServer, transactional_db: None
) -> None:
    who = seat("alpha")
    _load(who)
    for i, (code, item) in enumerate([("C011", "점적 4롤"), ("C012", "석회고토 3포")]):
        m = _paste(who, HEAD + f"[김영수] [오전 9:0{i}] {item}")[-1]
        data = _card(who, m) | {"customer": code, "delivery_date": "2026-04-15"}
        assert _press(who, m, data, "confirm").status_code == 303
    page.set_viewport_size({"width": 390, "height": 844})
    _open(page, live_server, who, m)
    page.goto(who.url("dispatch/?day=2026-04-15"))

    phone = page.get_by_role("cell").get_by_text("010-0000-1012")
    expect(phone).to_be_visible()
    table, box = page.get_by_role("table").evaluate(WIDTHS)
    assert table <= box
    name = page.get_by_role("cell").get_by_text("김영수").last
    below, label = phone.bounding_box(), name.bounding_box()
    assert below and label and below["y"] >= label["y"] + label["height"]

    page.set_viewport_size({"width": 720, "height": 844})  # 390 의 좁힘이 번지지 않는다(#432)
    column = page.get_by_role("columnheader", name="품목 · 수량").bounding_box()
    assert column and column["width"] > 200

    page.set_viewport_size({"width": 1280, "height": 844})  # 넓은 화면은 한 줄
    wide, label = phone.bounding_box(), name.bounding_box()
    assert wide and label and abs(wide["y"] - label["y"]) < label["height"]


@pytest.mark.parametrize("item", ["점적 4롤", "석회고토 3포"])
def test_the_unwritten_badge_reads_across(
    page: Page, live_server: LiveServer, transactional_db: None, item: str
) -> None:
    who = seat("alpha")
    _load(who)
    for code in ("C011", "C012"):
        m = _paste(who, HEAD + f"[김영수] [오전 9:{code[-2:]}] {item}")[-1]
        data = _card(who, m) | {"customer": code, "delivery_date": "2026-04-15"}
        assert _press(who, m, data, "confirm").status_code == 303
    page.set_viewport_size({"width": 390, "height": 844})
    _open(page, live_server, who, m)
    page.goto(who.url("dispatch/?day=2026-04-15"))

    badge = page.get_by_text("엑셀에 아직 안 씀").first.bounding_box()
    assert badge and badge["height"] < 60  # 낱말 단위로만 꺾인다(세 줄 이하)
    table, box = page.get_by_role("table").evaluate(WIDTHS)
    assert table <= box
