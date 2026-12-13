"""카드의 「확인」: 거래처 패널에서 고른 곳과 막힌 화면의 「뺀 줄」(#432)."""

import re

import pytest
from sandcorp_kit.core.context import with_tenant

from accounts.testing import Seat
from orders.tests.test_customers import (
    PHONED,
    _card,
    _codes,
    _fresh,
    _load,
    _page,
    _paste,
    _proposal,
    _screen,
    _state,
    _two,
)
from orders.tests.test_stale_card import _press
from proposals.models import ProposalMessage


def _bundle(who: Seat) -> set[tuple[str, str]]:
    with with_tenant(who.tenant):
        return set(ProposalMessage.objects.values_list("message_id", "proposal__state"))


def _blocked(page: str):  # type: ignore[no-untyped-def]
    """막힌 화면의 초안 폼이 보낼 값. `gone` 은 여러 개다."""
    return _screen(page) | {"gone": re.findall(r'name="gone" value="(\d+)"', page)}


def test_a_panel_pick_confirms_this_order_only(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    _load(a)
    first, second = _two(a)
    bundle, draft = _bundle(a), _fresh(a, second).draft

    res = _press(a, first, _card(a, first) | {"panel-other": "C007"}, "confirm")

    assert res.status_code == 303
    assert _codes(a, first) == ["C007"]
    proposal = _proposal(a)
    assert proposal.state == "proposed"
    assert _bundle(a) == bundle
    assert (_state(a, second), _fresh(a, second).draft) == ("pending", draft)


@pytest.mark.parametrize(
    "picks",
    [
        {"customer": "C011", "panel-other": "C012"},
        {"panel-candidate": "C007", "panel-other": "C012"},
    ],
)
def test_two_different_picks_block_the_confirm(
    two_tenants: tuple[Seat, Seat], picks: dict[str, str]
) -> None:
    a, _ = two_tenants
    _load(a)
    (m,) = _paste(a, PHONED)

    res = _press(a, m, _card(a, m) | picks, "confirm")

    assert res.status_code == 400
    assert "거래처가 서로 다름" in res.content.decode()
    assert (_state(a, m), _codes(a, m)) == ("pending", [])


def test_a_pick_that_is_not_in_the_ledger_blocks_the_confirm(
    two_tenants: tuple[Seat, Seat],
) -> None:
    a, _ = two_tenants
    _load(a)
    (m,) = _paste(a, PHONED)

    res = _press(a, m, _card(a, m) | {"panel-other": "C999"}, "confirm")

    assert res.status_code == 400
    assert _codes(a, m) == []


def test_the_pick_stays_on_a_screen_blocked_for_another_reason(
    two_tenants: tuple[Seat, Seat],
) -> None:
    a, _ = two_tenants
    _load(a)
    (m,) = _paste(a, PHONED)

    res = _press(a, m, _card(a, m) | {"qty-0": "", "panel-other": "C012"}, "confirm")

    page = res.content.decode()
    assert res.status_code == 400
    assert '<option value="C012" selected>' in page
    assert "<details open>" in page
    # 막힌 화면에서 그대로 다시 누르면 고른 곳으로 확인된다.
    again = _press(a, m, _card(a, m) | {"qty-0": "3", "panel-other": "C012"}, "confirm")
    assert again.status_code == 303
    assert _codes(a, m) == ["C012"]


@pytest.mark.parametrize("note", ["", "문 앞 · 뺀 줄: 은 그대로 두세요"])
def test_a_blocked_screen_does_not_put_the_dropped_line_into_the_note(
    two_tenants: tuple[Seat, Seat], note: str
) -> None:
    a, _ = two_tenants
    _load(a)
    (m,) = _paste(a, PHONED + "\n석회고토 3포")
    pick = {"panel-other": "C007", "note": note}

    res = _press(a, m, _card(a, m, 0) | pick | {"qty-1": ""}, "confirm")

    page = res.content.decode()
    assert res.status_code == 400
    assert f'name="note" class="sc-input" value="{note}"' in page
    assert "뺀 줄: 상토 10포" in page  # 화면에는 보인다
    assert '<input type="hidden" name="gone" value="0">' in page
    # 막힌 화면에서 확인하면 뺀 줄은 빠진 채 비고에 한 번 남는다.
    form = _blocked(page) | {"qty-0": "3", "panel-other": "C007"}
    assert _press(a, m, form, "confirm").status_code == 303
    saved = _fresh(a, m).draft
    assert [x["raw"] for x in saved["lines"]] == ["석회고토 3포"]
    assert saved["note"].count("뺀 줄: 상토 10포") == 1
    assert saved["note"].startswith(note)


def test_the_blocked_screen_of_two_dropped_lines_keeps_both(
    two_tenants: tuple[Seat, Seat],
) -> None:
    a, _ = two_tenants
    _load(a)
    (m,) = _paste(a, PHONED + "\n석회고토 3포\n점적 4롤")
    data = _card(a, m, 0, 1) | {"qty-2": "", "panel-other": "C007"}
    page = _press(a, m, data, "confirm").content.decode()

    form = _blocked(page) | {"qty-0": "4", "panel-other": "C007"}
    assert _press(a, m, form, "add_line").status_code == 303

    saved = _fresh(a, m).draft
    assert [x["raw"] for x in saved["lines"]] == ["점적 4롤", ""]
    assert "상토 10포" in saved["note"] and "석회고토 3포" in saved["note"]
    assert _page(a, m).count('name="gone"') == 0
