"""다른 사람이 고친 수량은 직원이 고른 값으로 확인된다(#472). AI 는 부르지 않는다."""

from __future__ import annotations

from decimal import Decimal

import pytest
from sandcorp_kit.ai.providers import FakeProvider
from sandcorp_kit.core.context import with_tenant

from accounts.testing import Seat
from intake.models import Message
from orders.models import Word
from orders.tests.test_card_draft import form, lines_of
from orders.tests.test_confirm_box import _load
from orders.tests.test_intake_read import _answer, _case, _fresh, _page, _post, _quote, _work

TEXT = (
    "[박민수] [오후 2:10] 선우길입니다 석회 5포 주문할게요\n"
    "[이영희] [오후 2:15] 아니다 10포로 해주세요"
)


@pytest.mark.parametrize("picked", [5, 10])
def test_the_picked_quantity_is_the_confirmed_one(
    two_tenants: tuple[Seat, Seat], picked: int
) -> None:
    a, _ = two_tenants
    _load(a)
    case = _case(
        1,
        2,
        customer=_quote(1, "선우길", code="C007"),
        sender=_quote(1, "박민수"),
        speakers=[_quote(1, "박민수"), _quote(2, "이영희")],
    )
    line = {
        "said": _quote(1, "석회"),
        "code": "F04",
        "matches": ["F04"],
        "qty": _quote(2, "10포", value=10),
        "before_qty": _quote(1, "5포", value=5),
    }
    items = {"lines": [line], "unused": [_quote(2, "아니다", why="정정됨")]}
    fake = FakeProvider().script(_answer({"cases": [case]}), _answer(items))
    m = _post(a, fake, TEXT)
    _work(fake)
    _work(fake)
    m = _fresh(a, m)
    page = _page(a, m)
    assert "박민수 5포 → 이영희 10포" in page
    assert 'data-qty="5포"' in page or ">5포<" in page
    url = a.url(f"m/{m.pk}/")
    day = {"delivery_date": "2026-12-15"}
    assert a.client.post(url, form(m, a, **day)).status_code == 400  # 고르기 전에는 막힌다
    assert _fresh(a, m).state == Message.State.PENDING
    chosen = {"qty-0": str(picked), "unit-0": "포", **day}
    assert a.client.post(url, form(_fresh(a, m), a, **chosen)).status_code == 303
    [order] = lines_of(a)
    assert order.code == "F04"
    assert order.qty == picked


def test_picking_the_earlier_quantity_teaches_no_unit(two_tenants: tuple[Seat, Seat]) -> None:
    """앞 수량을 고르고 확인했는데 뒤 수량으로 나눠 「가마니 = 0.5포」를 배우지 않는다."""
    a, _ = two_tenants
    _load(a)
    case = _case(
        1,
        2,
        customer=_quote(1, "선우길", code="C007"),
        sender=_quote(1, "박민수"),
        speakers=[_quote(1, "박민수"), _quote(2, "이영희")],
    )
    line = {
        "said": _quote(1, "석회"),
        "code": "F04",
        "matches": ["F04"],
        "qty": _quote(2, "10가마니", value=10),
        "unit": _quote(2, "가마니", value="가마니"),
        "before_qty": _quote(1, "5가마니", value=5),
    }
    items = {"lines": [line], "unused": [_quote(2, "아니다", why="정정됨")]}
    fake = FakeProvider().script(_answer({"cases": [case]}), _answer(items))
    text = TEXT.replace("5포", "5가마니").replace("10포", "10가마니")
    m = _post(a, fake, text)
    _work(fake)
    _work(fake)
    chosen = {"qty-0": "5", "unit-0": "포", "delivery_date": "2026-12-15"}
    assert a.client.post(a.url(f"m/{m.pk}/"), form(_fresh(a, m), a, **chosen)).status_code == 303
    with with_tenant(a.tenant):
        assert not Word.objects.filter(kind=Word.Kind.UNIT, key="가마니").exists()


def test_a_question_without_picks_takes_the_typed_quantity(
    two_tenants: tuple[Seat, Seat],
) -> None:
    """앞 수량을 모르면 고를 값 없이 앞사람의 줄을 보이고, 직원이 적은 수로 확인한다."""
    a, _ = two_tenants
    _load(a)
    case = _case(
        1,
        2,
        customer=_quote(1, "선우길", code="C007"),
        sender=_quote(1, "선우길 박사장"),
        speakers=[_quote(1, "선우길 박사장"), _quote(2, "선우길 이실장")],
    )
    line = {
        "said": _quote(2, "석회"),
        "code": "F04",
        "matches": ["F04"],
        "qty": _quote(2, "3포", value=3),
    }
    fake = FakeProvider().script(_answer({"cases": [case]}), _answer({"lines": [line]}))
    m = _post(a, fake, "[선우길 박사장] 석회 5포\n[선우길 이실장] 석회 3포 보내주세요")
    _work(fake)
    _work(fake)
    page = _page(a, _fresh(a, m))
    assert "「[선우길 박사장] 석회 5포」 → 선우길 이실장 3포. 수량이 몇인가요?" in page
    assert f'data-fill="{m.pk}-qty-0"' not in page
    url = a.url(f"m/{m.pk}/")
    day = {"delivery_date": "2026-12-15"}
    assert a.client.post(url, form(_fresh(a, m), a, **day)).status_code == 400
    typed = {"qty-0": "8", "unit-0": "포", **day}
    assert a.client.post(url, form(_fresh(a, m), a, **typed)).status_code == 303
    [order] = lines_of(a)
    assert (order.code, order.qty) == ("F04", Decimal(8))
