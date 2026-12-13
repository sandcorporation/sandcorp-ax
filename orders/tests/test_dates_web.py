"""배송일 물음이 화면·Slack·옛 초안에서 지나는 길(#338·#303)."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant

from accounts.testing import Seat
from intake import confirming
from intake.models import Message
from orders import parser as P
from orders import services
from orders.models import OrderLine
from orders.tests.test_customers import _card, _fresh, _load, _page, _paste
from slack import cards

SEOUL = ZoneInfo("Asia/Seoul")
NOON = datetime(2026, 12, 12, 12, 0, tzinfo=SEOUL)
ASKED = "박말순 상토 10포 "


def _post(who: Seat, m: Message, **fields: str):  # type: ignore[no-untyped-def]
    form = _card(who, _fresh(who, m)) | {"action": "confirm"} | fields
    return who.client.post(who.url(f"m/{m.pk}/"), form)


def _delivered(who: Seat, m: Message) -> list[str]:
    with with_tenant(who.tenant):
        return [str(x.delivery_on) for x in OrderLine.objects.filter(message=m)]


@pytest.fixture
def seat_a(two_tenants: tuple[Seat, Seat]):  # type: ignore[no-untyped-def]
    a, _ = two_tenants
    with use_clock(FixedClock(NOON)):
        _load(a)
        yield a


def test_two_days_are_picked_on_the_card(seat_a: Seat) -> None:
    (m,) = _paste(seat_a, ASKED + "내일 아니면 모레 오전")
    page = _page(seat_a, m)
    assert "12/13(일)" in page and "12/14(월)" in page and "「내일」" in page
    blocked = _post(seat_a, m)
    assert blocked.status_code == 400 and "배송일(내일·모레)" in blocked.content.decode()
    with with_tenant(seat_a.tenant):
        assert confirming.confirm_draft(m.pk, seat_a.user, via="slack") == 1
    with with_tenant(seat_a.tenant):
        card = str(cards.render_case(seat_a.tenant, m.pk))
    assert "배송일(내일·모레)" in card  # Slack 카드에 무엇이 빠졌는지 보인다
    assert _post(seat_a, m, **{"ask-date": "2026-12-14"}).status_code == 303
    assert _delivered(seat_a, m) == ["2026-12-14"]


def test_a_picked_day_stays_picked_after_other_edits(seat_a: Seat) -> None:
    (m,) = _paste(seat_a, ASKED + "내일 아니면 모레 오전")
    saved = _card(seat_a, m) | {"ask-date": "2026-12-14", "action": "add_line"}
    assert seat_a.client.post(seat_a.url(f"m/{m.pk}/"), saved).status_code == 303
    form = _card(seat_a, _fresh(seat_a, m))
    assert (form["delivery_date"], form["ask-date"]) == ("2026-12-14", "2026-12-14")
    assert _post(seat_a, m, **{"drop-1": "1", "qty-0": "11"}).status_code == 303
    assert _delivered(seat_a, m) == ["2026-12-14"]


def test_a_day_it_cannot_read_shows_the_words_until_a_date_is_typed(seat_a: Seat) -> None:
    (m,) = _paste(seat_a, ASKED + "12월 초")
    assert "「12월 초」 — 날짜를 확인하세요" in _page(seat_a, m)
    blocked = _post(seat_a, m)
    assert blocked.status_code == 400 and "배송일(12월 초)" in blocked.content.decode()
    with with_tenant(seat_a.tenant):
        assert confirming.confirm_draft(m.pk, seat_a.user, via="slack") == 1
    assert _post(seat_a, m, delivery_date="2026-12-18").status_code == 303
    assert _delivered(seat_a, m) == ["2026-12-18"]


@pytest.mark.parametrize(
    ("clock", "day"),
    [
        (datetime(2026, 12, 12, 23, 59, tzinfo=SEOUL), "2026-12-12"),
        (datetime(2026, 12, 13, 0, 1, tzinfo=SEOUL), "2027-01-12"),
    ],
)
def test_received_day_turns_at_midnight_in_seoul(
    two_tenants: tuple[Seat, Seat], clock: datetime, day: str
) -> None:
    a, _ = two_tenants
    with use_clock(FixedClock(clock)):
        _load(a)
        (m,) = _paste(a, ASKED + "12일 배송")
    assert m.draft["delivery_date"] == day


def _old(who: Seat, m: Message, **changes: Any) -> P.Draft:
    """물음이 생기기 전에 저장한 초안 — 다음날로 채워 둔 채."""
    with with_tenant(who.tenant):
        del m.draft["asks"]
        m.draft |= {"delivery_date": "2026-12-13", "date_flag": P.DATE_GUESSED} | changes
        return services.current_draft(m)


def test_old_guessed_draft_is_read_again_when_opened(seat_a: Seat) -> None:
    (m,) = _paste(seat_a, ASKED + "12월 초")
    draft = _old(seat_a, m)
    assert (draft.delivery_date, draft.date_flag) == ("", "")
    assert draft.asks and draft.asks[0].words == ["12월 초"]


def test_old_draft_keeps_the_date_a_person_typed(seat_a: Seat) -> None:
    (m,) = _paste(seat_a, ASKED + "12월 초")
    later = (NOON + timedelta(days=8)).date().isoformat()
    draft = _old(seat_a, m, delivery_date=later, date_flag="")
    assert draft.delivery_date == later
    assert not [x for x in P.validate(P.reference_from_dict({}), draft) if "ask." in x["field"]]
