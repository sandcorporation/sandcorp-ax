"""확인 카드가 보낸 값 읽기: 숫자가 아닌 수량(#397), 사람이 비운 거래처(#398)."""

import pytest
from sandcorp_kit.core.context import with_tenant

from accounts.testing import Seat
from intake.models import Message
from orders import flow
from orders.tests.test_customers import (
    HEAD,
    PHONED,
    _card,
    _fresh,
    _load,
    _paste,
    _state,
    _step,
    _tag,
)
from orders.tests.test_stale_card import _press

pytestmark = pytest.mark.usefixtures("recorded_drafts")

NOTE = "후문에 내려 주세요"


def _waiting(who: Seat) -> tuple[Message, dict[str, str]]:
    """거래처를 기다리는 주문과 그 화면에서 비고를 고친 폼."""
    (m,) = _paste(who, PHONED)
    return m, _card(who, m) | {"note": NOTE}


def _one(who: Seat) -> tuple[Message, dict[str, str]]:
    """거래처를 맞춘 주문 하나와 그 화면의 폼."""
    m, form = _waiting(who)
    assert _step(who, m, "same", candidate="C007", **form).status_code == 303
    return m, _card(who, m)


# ── 수량 (#397) ──────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("typed", "read"),
    [
        ("10포", None),
        ("10 개", None),
        ("10~12", None),
        ("열", None),
        ("모름", None),
        ("1,00", None),  # 천 단위 자리가 아닌 쉼표
        ("nan", None),
        ("inf", None),
        ("-Infinity", None),
        ("1e12", None),  # 장부 수량 칸에 담기지 않는다
        ("", None),
        ("1,000", 1000),
        (" 2.5 ", 2.5),
        ("77", 77),
    ],
)
def test_a_quantity_is_a_number_or_empty(typed: str, read: float | None) -> None:
    assert flow._number(typed) == read


@pytest.mark.parametrize("action", ["hold", "add_line"])
def test_a_quantity_that_is_not_a_number_does_not_stop_a_card_button(
    two_tenants: tuple[Seat, Seat], action: str
) -> None:
    a, _ = two_tenants
    _load(a)
    m, form = _one(a)

    assert _press(a, m, form | {"qty-0": "10포", "note": NOTE}, action).status_code == 303

    draft = _fresh(a, m).draft
    assert (draft["lines"][0]["qty"], draft["note"]) == (None, NOTE)


def test_a_quantity_that_is_not_a_number_does_not_stop_the_customer_button(
    two_tenants: tuple[Seat, Seat],
) -> None:
    a, _ = two_tenants
    _load(a)
    m, form = _waiting(a)

    assert _step(a, m, "same", candidate="C007", **form | {"qty-0": "10포"}).status_code == 303

    draft = _fresh(a, m).draft
    assert (draft["customer"]["code"], draft["lines"][0]["qty"], draft["note"]) == (
        "C007",
        None,
        NOTE,
    )


def test_a_comma_quantity_is_taken_as_the_number(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    _load(a)
    m, form = _one(a)

    assert _press(a, m, form | {"qty-0": "1,000"}, "hold").status_code == 303

    assert _fresh(a, m).draft["lines"][0]["qty"] == 1000


def test_a_blocked_confirm_shows_an_empty_quantity(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    _load(a)
    m, form = _one(a)

    blocked = _press(a, m, form | {"qty-0": "열"}, "confirm")

    assert blocked.status_code == 400
    page = blocked.content.decode()
    assert "1줄 수량" in page
    assert 'value="nan"' not in page and 'value=""' in _tag(page, f"{m.pk}-qty-0")
    assert _state(a, m) == "pending"


# ── 거래처 칸 (#398) ─────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("action", ["hold", "add_line"])
def test_a_cleared_customer_stays_cleared(two_tenants: tuple[Seat, Seat], action: str) -> None:
    a, _ = two_tenants
    _load(a)
    m, form = _one(a)
    cleared = {k: v for k, v in form.items() if k not in ("customer", "customer_other")}

    assert _press(a, m, cleared | {"customer": ""}, action).status_code == 303

    assert _fresh(a, m).draft["customer"]["code"] is None
    assert _card(a, m).get("customer", "") == ""
    confirm = _press(a, m, _card(a, m), "confirm")
    assert confirm.status_code == 400 and "거래처" in confirm.content.decode()
    with with_tenant(a.tenant):
        assert Message.objects.get(pk=m.pk).customer_code == ""


def test_a_hidden_customer_box_keeps_the_customer_matched_meanwhile(
    two_tenants: tuple[Seat, Seat],
) -> None:
    a, _ = two_tenants
    _load(a)
    _paste(a, PHONED)
    first, second = _paste(a, HEAD + "[길동농장] [오전 9:05] 상토 5포 010-0000-1007")
    form = _card(a, second) | {"note": NOTE}  # 거래처를 기다리는 화면
    assert _step(a, first, "same", candidate="C007", **_card(a, first)).status_code == 303

    assert _press(a, second, form, "hold").status_code == 303

    draft = _fresh(a, second).draft
    assert (draft["customer"]["code"], draft["note"], _state(a, second)) == ("C007", NOTE, "held")
