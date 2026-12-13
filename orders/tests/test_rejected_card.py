"""거절되는 카드·결정 폼은 고친 값을 말없이 버리지 않는다(#391·#392)."""

from typing import Any

import pytest
from sandcorp_kit.core.context import with_tenant

from accounts.testing import Seat, seat
from connector.models import Write
from intake.models import Message
from orders.models import OrderLine
from orders.tests.test_customers import (
    HEAD,
    PHONED,
    _card,
    _confirm,
    _fresh,
    _load,
    _page,
    _paste,
    _state,
    _step,
    _two,
)
from orders.tests.test_ledger_writes import _ready
from orders.tests.test_stale_card import STALE, _press

pytestmark = pytest.mark.usefixtures("recorded_drafts")

EDITS = {"qty-0": "77", "delivery_date": "2026-04-20", "note": "후문에 내려 주세요"}
LATE = "이미 확인한 건이라 고친 값은 들어가지 않았습니다"


def _values(who: Seat, m: Message) -> tuple[str, str, str]:
    d = _fresh(who, m).draft
    return str(d["lines"][0]["qty"]), d["delivery_date"], d["note"]


def _pair(who: Seat) -> tuple[Message, Message]:
    """같은 새 손님의 주문 둘(전화로 후보가 뜬다)."""
    _load(who)
    _paste(who, PHONED)
    first, second = _paste(who, HEAD + "[길동농장] [오전 9:05] 상토 5포 010-0000-1007")
    return first, second


def _match_first(who: Seat, first: Message) -> None:
    assert _step(who, first, "same", candidate="C007", **_card(who, first)).status_code == 303


def _ledger(who: Seat) -> tuple[list[Any], list[Any]]:
    """확인한 줄과 엑셀에 쓸 일감."""
    with with_tenant(who.tenant):
        return (
            list(OrderLine.objects.order_by("ref").values_list("ref", "qty", "note")),
            list(Write.objects.order_by("pk").values_list("pk", "lines", "job__payload")),
        )


@pytest.mark.parametrize(
    ("step", "picked"),
    [("same", {"candidate": "C007"}), ("other", {"other": "C001"}), ("new", {})],
)
def test_a_button_on_an_already_matched_order_keeps_the_edits(
    two_tenants: tuple[Seat, Seat], step: str, picked: dict[str, str]
) -> None:
    a, _ = two_tenants
    first, second = _pair(a)
    seen = _card(a, second)  # 맞추기 전에 열어 둔 화면
    _match_first(a, first)

    assert _step(a, second, step, **(seen | EDITS | picked)).status_code == 303

    assert _values(a, second) == ("77", "2026-04-20", "후문에 내려 주세요")
    assert _fresh(a, second).draft["customer"]["code"] == "C007"
    assert "이미 맞춤 끝" in _page(a, second)


def test_an_already_matched_order_whose_lines_changed_says_nothing_was_saved(
    two_tenants: tuple[Seat, Seat],
) -> None:
    a, _ = two_tenants
    first, second = _pair(a)
    seen = _card(a, second)
    assert _press(a, second, seen, "add_line").status_code == 303
    _match_first(a, first)
    before = _fresh(a, second).draft

    assert _step(a, second, "same", candidate="C007", **(seen | EDITS)).status_code == 303

    assert _fresh(a, second).draft == before
    page = _page(a, second)
    assert "이미 맞춤 끝" in page and STALE in page


@pytest.mark.parametrize(("role", "status"), [("staff", 403), ("owner", 409)])
def test_a_refused_ledger_write_keeps_the_edits(db: None, role: str, status: int) -> None:
    """권한 없음(403)·도우미 없음(409)."""
    who = seat("rv-a", role=role)
    _load(who)
    (m,) = _paste(who)
    assert _step(who, m, "new").status_code == 303
    form = _card(who, m) | EDITS

    refused = _step(who, m, "write", name="들녘농원", code="C100", **form)

    assert refused.status_code == status
    assert _values(who, m) == ("77", "2026-04-20", "후문에 내려 주세요")


def test_a_button_on_an_order_confirmed_meanwhile_says_the_edits_were_not_taken(
    two_tenants: tuple[Seat, Seat],
) -> None:
    a, _ = two_tenants
    first, second = _pair(a)
    seen = _card(a, second)
    _match_first(a, first)
    assert _confirm(a, _fresh(a, second)).status_code == 303
    before = _ledger(a)

    late = _step(a, second, "same", candidate="C007", **(seen | EDITS))

    assert late.status_code == 303 and f"/c/{second.pk}/" in late["Location"]
    page = a.client.get(late["Location"]).content.decode()
    assert "이미 맞춤 끝" in page and LATE in page
    assert _ledger(a) == before


def test_a_match_for_a_waiting_confirmed_order_says_the_edits_were_not_taken(
    two_tenants: tuple[Seat, Seat],
) -> None:
    a, _ = two_tenants
    _load(a)
    first, _second = _two(a)
    assert _step(a, first, "new").status_code == 303
    seen = _card(a, first)
    assert _confirm(a, first).status_code == 303  # 거래처 대기

    late = _step(a, first, "sameas", same_code="C007", **(seen | EDITS))

    assert late.status_code == 303 and f"/c/{first.pk}/" in late["Location"]
    page = a.client.get(late["Location"]).content.decode()
    assert "맞춤 끝" in page and LATE in page
    with with_tenant(a.tenant):
        [line] = OrderLine.objects.filter(message=first)
    assert (line.customer_code, int(line.qty)) == ("C007", 10)


@pytest.mark.parametrize("action", ["confirm", "skip", "hold", "add_line"])
def test_a_decision_on_a_confirmed_order_says_so_and_shows_it(
    two_tenants: tuple[Seat, Seat], action: str
) -> None:
    a, _ = two_tenants
    _ready(a)
    (m,) = _paste(a, PHONED)
    _match_first(a, m)
    form = _card(a, m)
    assert _press(a, m, form, "confirm").status_code == 303
    before = _ledger(a)
    assert before[1]

    again = _press(a, m, form | {"qty-0": "99"}, action)

    assert again.status_code == 303 and f"/c/{m.pk}/" in again["Location"]
    page = a.client.get(again["Location"]).content.decode()
    assert LATE in page
    assert _ledger(a) == before and _state(a, m) == "confirmed"


def test_a_confirm_on_a_dropped_order_says_so_and_shows_it(
    two_tenants: tuple[Seat, Seat],
) -> None:
    a, _ = two_tenants
    _load(a)
    (m,) = _paste(a, PHONED)
    form = _card(a, m)
    assert _press(a, m, form, "skip").status_code == 303

    again = _press(a, m, form | EDITS, "confirm")

    assert again.status_code == 303 and f"?m={m.pk}" in again["Location"]
    page = a.client.get(again["Location"]).content.decode()
    assert "이미 버린 건이라 고친 값은 들어가지 않았습니다" in page
    assert f"/m/{m.pk}/" in page  # 버린 건의 되살리기
    assert _state(a, m) == "skipped"
