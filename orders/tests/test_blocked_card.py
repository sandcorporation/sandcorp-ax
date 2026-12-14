"""막힌 카드에서 이어 고치기: 뺀 줄을 되살리고, 화면이 채운 단위라는 표시는 돌아온다(#465)."""

from __future__ import annotations

import re

import pytest
from sandcorp_kit.core.context import with_tenant

from accounts.testing import Seat
from orders.models import OrderLine
from orders.tests.test_customers import PHONED, _card, _fresh, _load, _page, _paste, _screen
from orders.tests.test_stale_card import _press

pytestmark = pytest.mark.usefixtures("recorded_drafts")

TWO = PHONED + "\n석회고토 3포"


def test_a_dropped_line_comes_back_with_the_edited_values(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    _load(a)
    (m,) = _paste(a, TWO)
    edited = _card(a, m, 0) | {"qty-0": "7", "qty-1": "", "panel-other": "C007"}

    page = _press(a, m, edited, "confirm").content.decode()
    blocked = _screen(page)

    assert "빈 칸: 2줄 수량" in page  # 뺀 1줄을 그린 화면의 번호다
    assert 'name="qty-1" class="sc-input ax-mono" inputmode="decimal" value="" aria-invalid' in page
    assert (blocked["drop-0"], blocked["qty-0"], blocked.get("drop-1")) == ("1", "7", None)
    again = blocked | {"qty-1": "4", "panel-other": "C007"}
    del again["drop-0"]  # 「빼기」를 푼다
    assert _press(a, m, again, "confirm").status_code == 303
    with with_tenant(a.tenant):
        saved = list(OrderLine.objects.all())
    assert sorted(int(x.qty) for x in saved) == [4, 7]
    assert not any("뺀 줄" in x.note for x in saved)


def test_the_filled_unit_mark_comes_back_and_changes_nothing_else(
    two_tenants: tuple[Seat, Seat],
) -> None:
    a, _ = two_tenants
    _load(a)
    (m,) = _paste(a, TWO)
    read = _card(a, m)
    assert (read["auto-0"], read["auto-1"]) == ("", "")  # 글에서 읽은 단위에는 없다

    form = read | {"qty-1": "", "panel-other": "C007"}
    marked = form | {"unit-0": "박스", "auto-0": "박스", "auto-1": "롤"}
    plain = _press(a, m, form | {"unit-0": "박스"}, "confirm")
    res = _press(a, m, marked, "confirm")

    errors = r'aria-invalid="true"|<li>[^<]*</li>'
    assert (res.status_code, re.findall(errors, res.content.decode())) == (
        plain.status_code,
        re.findall(errors, plain.content.decode()),
    )
    back = _screen(res.content.decode())
    assert (back["unit-0"], back["auto-0"], back["auto-1"]) == ("박스", "박스", "")

    assert _press(a, m, marked, "add_line").status_code == 303
    again = _screen(_page(a, m))
    assert (again["auto-0"], again["auto-1"]) == ("박스", "")
    assert _fresh(a, m).draft["lines"][0]["unit"] == "박스"
