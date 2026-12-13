"""「품목일 수 있음」 알림은 확인 단추 자리에 보이고, 카드를 안 보는 확인 길은 막힌다(#428)."""

from __future__ import annotations

import re

import pytest
from sandcorp_kit.core.context import with_tenant

from accounts.testing import Seat
from intake import confirming, slack_cases
from intake.models import Message
from orders.tests.test_customers import HEAD, _card, _fresh, _load, _page, _paste

pytestmark = pytest.mark.usefixtures("recorded_drafts")

NOTICE = "품목일 수 있음: 장갑"


@pytest.fixture
def seat_a(two_tenants: tuple[Seat, Seat]) -> Seat:
    a, _ = two_tenants
    _load(a)
    return a


def _order(who: Seat, row: str) -> Message:
    (m,) = _paste(who, f"{HEAD}[박말순] [오전 9:00] 상토 10포\n{row}")
    return m


@pytest.mark.django_db
@pytest.mark.parametrize("row", ["장갑", "장갑 부탁드려요"])
def test_the_notice_sits_by_the_confirm_button(seat_a: Seat, row: str) -> None:
    m = _order(seat_a, row)
    page = _page(seat_a, m)
    actions = page[page.index('class="ax-actions"') :]
    actions = actions[: actions.index("</form>")]
    assert NOTICE in actions
    button = re.search(r'<button[^>]*value="confirm"[^>]*>', actions)
    assert button and 'aria-describedby="ok-note"' in button[0]
    assert page.count(NOTICE) == 1  # 위 경고 목록에 겹쳐 두지 않는다


@pytest.mark.django_db
@pytest.mark.parametrize("row", ["장갑", "장갑 부탁드려요"])
def test_slack_does_not_confirm_an_order_with_the_notice(seat_a: Seat, row: str) -> None:
    m = _order(seat_a, row)
    with with_tenant(seat_a.tenant):
        assert confirming.confirm_draft(m.pk, seat_a.user, via="slack") == 1
        case = slack_cases.case_of(Message.objects.get(pk=m.pk))
    assert case.missing == 1 and case.missing_names == (NOTICE,)
    assert _fresh(seat_a, m).state == Message.State.PENDING
    # 카드에서는 그대로 확인된다
    form = _card(seat_a, m) | {"action": "confirm"}
    assert seat_a.client.post(seat_a.url(f"m/{m.pk}/"), form).status_code == 303
    assert _fresh(seat_a, m).state == Message.State.CONFIRMED


@pytest.mark.django_db
def test_slack_still_confirms_an_order_without_the_notice(seat_a: Seat) -> None:
    m = _order(seat_a, "감사합니다")
    with with_tenant(seat_a.tenant):
        assert confirming.confirm_draft(m.pk, seat_a.user, via="slack") == 0
