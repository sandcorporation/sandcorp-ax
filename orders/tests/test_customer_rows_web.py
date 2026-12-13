"""한 줄에 한 손님 — 화면·Slack·옛 초안에서 지나는 길(#336)."""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant

from accounts.testing import Seat
from intake import confirming
from intake.models import Message
from orders import services
from orders.models import OrderLine
from orders.tests.test_customers import _card, _fresh, _load, _page, _paste
from slack import cards

NOON = datetime(2026, 12, 12, 12, 0, tzinfo=ZoneInfo("Asia/Seoul"))
THREE = "김영수 상토 10포\n박말순 고토 5포\n편옥자 복합비료 3포"
MIXED = "박말순 고토 5포, 편옥자 상토 3포"
GUIDE = "손님마다 빈 줄로 띄우세요"


@pytest.fixture
def seat_a(two_tenants: tuple[Seat, Seat]):  # type: ignore[no-untyped-def]
    a, _ = two_tenants
    with use_clock(FixedClock(NOON)):
        _load(a)
        yield a


def _post(who: Seat, m: Message, action: str = "confirm", **fields: str):  # type: ignore[no-untyped-def]
    form = _card(who, _fresh(who, m)) | {"action": action} | fields
    return who.client.post(who.url(f"m/{m.pk}/"), form)


def test_three_rows_pasted_make_three_cards(seat_a: Seat) -> None:
    got = _paste(seat_a, THREE)
    assert [[x["qty"] for x in m.draft["lines"]] for m in got] == [[10], [5], [3]]
    assert "손님 확인" not in _page(seat_a, got[1])


def test_mixed_customers_are_not_confirmed_until_one_is_chosen(seat_a: Seat) -> None:
    (m,) = _paste(seat_a, MIXED)
    page = _page(seat_a, m)
    assert GUIDE in page and "손님 확인 · 박말순, 편옥자" in page
    blocked = _post(seat_a, m, customer="C001")
    assert blocked.status_code == 400 and GUIDE in blocked.content.decode()
    with with_tenant(seat_a.tenant):
        assert confirming.confirm_draft(m.pk, seat_a.user, via="slack") == 2  # 거래처·손님 확인
        assert GUIDE in str(cards.render_case(seat_a.tenant, m.pk))  # Slack 카드에 빠진 것
        assert not OrderLine.objects.filter(message=m).exists()
    assert _post(seat_a, m, customer="C001", **{"ask-split": "one"}).status_code == 303
    with with_tenant(seat_a.tenant):
        assert OrderLine.objects.filter(message=m).count() == 2


def test_one_customer_order_is_not_asked_again(seat_a: Seat) -> None:
    (m,) = _paste(seat_a, MIXED)
    saved = _post(seat_a, m, "add_line", customer="C001", **{"ask-split": "one"})
    assert saved.status_code == 303
    page = _page(seat_a, m)
    assert GUIDE not in page
    assert _card(seat_a, _fresh(seat_a, m))["ask-split"] == "one"


def test_draft_saved_before_the_question_opens_with_it(seat_a: Seat) -> None:
    (m,) = _paste(seat_a, MIXED)
    with with_tenant(seat_a.tenant):
        del m.draft["asks"]
        draft = services.current_draft(m)
    assert draft.split_ask and draft.split_ask.words == ["박말순", "편옥자"]
