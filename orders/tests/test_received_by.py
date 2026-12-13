"""장부·엑셀의 「받은 사람」은 로그인 계정이 아니라 사람 이름이다(#405)."""

import pytest
from sandcorp_kit.core.context import with_tenant

from accounts.testing import Seat, seat
from intake.models import Message
from orders.models import OrderLine
from orders.tests import test_confirm_box as box

pytestmark = pytest.mark.usefixtures("recorded_drafts")

ORDER = "[선우길] [오전 9:00] 상토 10포"


def _named(who: Seat, first: str, last: str = "") -> Seat:
    who.user.first_name, who.user.last_name = first, last
    who.user.save(update_fields=["first_name", "last_name"])
    return who


def _waiting(who: Seat) -> Message:
    assert who.client.post(who.url(), {"text": ORDER}).status_code == 303
    return box._messages(who)[-1]


def _confirmed_by(who: Seat) -> str:
    """주문 하나를 확인해 남은 장부 줄의 「받은 사람」."""
    m = _waiting(who)
    form = box._form(m) | {"dup-0": [r.ref for r in _lines(who)]}  # 같은 주문 → 따로 넣기
    assert who.client.post(who.url(f"m/{m.pk}/"), form).status_code == 303
    return _lines(who)[-1].by


def _lines(who: Seat) -> list[OrderLine]:
    with with_tenant(who.tenant):
        return list(OrderLine.objects.order_by("ref"))


def test_the_ledger_takes_the_persons_name_and_leaves_stored_lines(
    two_tenants: tuple[Seat, Seat],
) -> None:
    a, _ = two_tenants
    box._load(a)
    assert _confirmed_by(a) == a.user.username  # 이름이 없으면 지금처럼

    assert _confirmed_by(_named(a, "김담당")) == "김담당"
    assert [x.by for x in _lines(a)] == [a.user.username, "김담당"]


def test_a_long_name_fits_the_column(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    box._load(a)
    assert _confirmed_by(_named(a, "가" * 80, "나" * 80)) == "가" * 80 + " " + "나" * 19


def test_two_people_with_one_name_are_still_two_people(two_tenants: tuple[Seat, Seat]) -> None:
    """두 번 누름(#395)은 이름이 아니라 계정으로 가린다."""
    a, _ = two_tenants
    box._load(a)
    _named(a, "김담당")
    other = _named(seat(a.tenant.slug, email="second@example.test"), "김담당")
    m = _waiting(a)
    form = box._form(m)
    assert a.client.post(a.url(f"m/{m.pk}/"), form).status_code == 303

    theirs = other.client.post(other.url(f"m/{m.pk}/"), form)
    page = other.client.get(theirs["Location"]).content.decode()
    assert "이미" in page and [x.by for x in _lines(a)] == ["김담당"]
