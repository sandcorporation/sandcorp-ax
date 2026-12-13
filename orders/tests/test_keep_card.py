"""다른 화면에 다녀와도 고치던 값이 남는다(#422) — 브라우저가 되살릴지 가르는 화면의 표시."""

import re

import pytest

from accounts.testing import Seat, seat
from intake.models import Message
from orders.tests.test_customers import PHONED, _card, _load, _page, _paste, _step
from orders.tests.test_stale_card import _press

pytestmark = pytest.mark.usefixtures("recorded_drafts")


def _mark(page: str, name: str) -> str:
    found = re.search(rf'<section [^>]*\bdata-{name}="([^"]*)"', page)
    assert found, name
    return found[1]


def _one(who: Seat) -> Message:
    _load(who)
    (m,) = _paste(who, PHONED)
    assert _step(who, m, "same", candidate="C007", **_card(who, m)).status_code == 303
    return m


def test_the_card_says_which_case_and_draft_it_shows(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    m = _one(a)

    page = _page(a, m)

    assert _mark(page, "keep") == str(m.pk)
    assert _mark(page, "customer") == "C007"
    assert _mark(page, "seen") == _mark(_page(a, m), "seen")  # 다녀온 것만으로는 같다
    assert "data-unsaved" not in page
    queue = re.search(r'<div hidden data-queue="orders" data-open="([^"]*)"', page)
    assert queue and queue[1].split() == [str(m.pk)]


def test_the_seen_mark_changes_when_someone_else_edits_or_holds(
    two_tenants: tuple[Seat, Seat],
) -> None:
    a, _ = two_tenants
    m = _one(a)
    other = seat(a.tenant.slug, email="second@example.test")
    before = _mark(_page(a, m), "seen")

    assert _press(other, m, _card(other, m) | {"note": "뒷문"}, "add_line").status_code == 303
    edited = _mark(_page(a, m), "seen")
    assert _press(other, m, _card(other, m), "hold").status_code == 303
    held = _mark(_page(a, m), "seen")

    assert len({before, edited, held}) == 3


def test_a_decided_case_is_not_in_the_open_list(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    m = _one(a)

    assert _press(a, m, _card(a, m), "skip").status_code == 303

    page = a.client.get(a.url()).content.decode()
    assert '<div hidden data-queue="orders" data-open=""' in page


def test_a_blocked_confirm_marks_the_shown_values_as_unsaved(
    two_tenants: tuple[Seat, Seat],
) -> None:
    a, _ = two_tenants
    m = _one(a)

    blocked = _press(a, m, _card(a, m) | {"qty-0": "", "note": "후문"}, "confirm")

    assert blocked.status_code == 400
    assert "data-unsaved" in blocked.content.decode()
