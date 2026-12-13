"""파일로 넣은 장부의 중복 의심·단위 표시(#288, S16·S17). 두 사용 예."""

from __future__ import annotations

from datetime import datetime
from typing import Any

import pytest
from sandcorp_kit.core.context import with_tenant

from accounts.testing import Seat
from intake.models import Message
from intake.tests.test_ledger_copy import FARM_BOOK, FARM_MAP, OFFICE_BOOK, OFFICE_MAP, Choices
from orders import draft as drafting
from orders import services
from orders.tests.test_export import _filed, _paste

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.usefixtures("recorded_drafts")]


def _with_who(
    book: dict[str, list[list[Any]]], choices: Choices
) -> tuple[dict[str, list[list[Any]]], Choices]:
    """주문 탭에 넣은 때·넣은 사람 열을 더해 맞춘 예."""
    head, row = book["주문"]
    kind, id_col, columns = choices["주문"]
    at, by = (chr(ord("A") + len(head) + n) for n in (0, 1))
    orders = [[*head, "입력 때", "입력자"], [*row, datetime(2026, 4, 13, 17, 20), "이담당"]]
    return book | {"주문": orders}, choices | {
        "주문": (kind, id_col, columns | {at: "at", by: "by"})
    }


def _draft(who: Seat, message: Message) -> drafting.Draft:
    with with_tenant(who.tenant):
        return services.current_draft(message)


def _card(who: Seat, message: Message) -> str:
    return who.client.get(who.url(f"?m={message.pk}")).content.decode()


@pytest.mark.parametrize("who_mapped", [True, False], ids=["with_who", "without_who"])
def test_pasting_an_order_already_in_the_file_ledger_is_a_suspected_duplicate(
    who_mapped: bool,
) -> None:
    # 사무용품 주문 탭에는 id 열이 없다.
    book, choices = (OFFICE_BOOK, OFFICE_MAP)
    if who_mapped:
        book, choices = _with_who(book, choices)
    admin = _filed(book, choices)

    message = _paste(admin, "[문구점] [오전 9:00] 볼펜 10EA")
    page = _card(admin, message)
    assert "장부에 같은 주문" in page
    origin = "4/13 17:20 · 입력 이담당" if who_mapped else "4/13"
    assert f"볼펜 0.5 10EA [미출고] ({origin})</span>" in page
    assert "입력 ?" not in page


def test_farm_file_ledger_duplicate_shows_who_entered_it() -> None:
    admin = _filed(*_with_who(FARM_BOOK, FARM_MAP))
    page = _card(admin, _paste(admin, "[박말순] [오전 9:00] 고토 4포"))
    assert "4포 [미출고] (4/13 17:20 · 입력 이담당)" in page


@pytest.mark.parametrize(
    ("book", "choices", "line", "expected", "flag"),
    [
        (OFFICE_BOOK, OFFICE_MAP, "[문구점] [오전 9:00] 볼펜 30", (30, "EA"), "단위 없음"),
        (OFFICE_BOOK, OFFICE_MAP, "[문구점] [오전 9:00] 볼펜 2박스", (2, "박스"), "환산 확인"),
        (FARM_BOOK, FARM_MAP, "[박말순] [오전 9:00] 고토 30", (30, "포"), "단위 없음"),
        (FARM_BOOK, FARM_MAP, "[박말순] [오전 9:00] 고토 2박스", (2, "박스"), "환산 확인"),
    ],
    ids=["office_none", "office_other", "farm_none", "farm_other"],
)
def test_units_come_from_the_file_price_list(
    book: dict[str, list[list[Any]]],
    choices: Choices,
    line: str,
    expected: tuple[int, str],
    flag: str,
) -> None:
    admin = _filed(book, choices)
    message = _paste(admin, line)
    [found] = _draft(admin, message).lines
    assert (found.qty, found.unit) == expected
    assert flag in found.unit_flag
    assert found.unit_flag in _card(admin, message)
