"""카드의 「확인」: 거래처 패널에서 고른 곳과 막힌 화면의 「뺀 줄」(#432)."""

import re

import pytest
from sandcorp_kit.core.context import with_tenant

from accounts.testing import Seat
from intake import confirming
from orders.tests.test_customers import (
    AGAIN,
    HEAD,
    NEW,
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
    _step,
    _two,
    _writes,
)
from orders.tests.test_stale_card import _press
from proposals.models import CustomerProposal, ProposalMessage

pytestmark = pytest.mark.usefixtures("recorded_drafts")


def _bundle(who: Seat) -> set[tuple[str, str]]:
    with with_tenant(who.tenant):
        return set(ProposalMessage.objects.values_list("message_id", "proposal__state"))


def _blocked(page: str):  # type: ignore[no-untyped-def]
    """막힌 화면의 초안 폼이 보낼 값. `gone` 은 여러 개다."""
    return _screen(page) | {"gone": re.findall(r'name="gone" value="(\d+)"', page)}


def _panel(page: str) -> dict[str, str]:
    """패널에 골라 둔 채 그려진 곳 — ax.js 가 「확인」에 `panel-` 로 보낸다."""
    picked = {}
    for name in ("other", "same_code"):
        select = re.search(rf'<select id="[^"]+" name="{name}".*?</select>', page, re.S)
        if select and (found := re.search(r'<option value="([^"]+)" selected>', select[0])):
            picked[f"panel-{name}"] = found[1]
    if found := re.search(r'name="candidate" value="([^"]+)" checked', page):
        picked["panel-candidate"] = found[1]
    return picked


def _states(who: Seat) -> list[str]:
    with with_tenant(who.tenant):
        return list(CustomerProposal.objects.order_by("created_at").values_list("state", flat=True))


PICKED = "고른 거래처 · 확인 전"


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
    assert _bundle(a) == bundle - {(first.pk, "proposed")}  # 남은 건의 제안은 남는다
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


@pytest.mark.parametrize(("step", "name"), [("", "other"), ("new", "same_code")])
@pytest.mark.parametrize("action", ["add_line", "hold"])
def test_the_pick_survives_a_redraw_of_the_card(
    two_tenants: tuple[Seat, Seat], step: str, name: str, action: str
) -> None:
    a, _ = two_tenants
    _load(a)
    (m,) = _paste(a)
    if step:
        assert _step(a, m, step, **_card(a, m)).status_code == 303

    pick = {f"panel-{name}": "C012"}
    assert _press(a, m, _card(a, m) | pick, action).status_code == 303

    page = _page(a, m)
    assert _panel(page) == pick and PICKED in page
    assert not _fresh(a, m).draft["customer"]["code"]  # 고르던 곳일 뿐 정한 것이 아니다
    form = _card(a, m) | _panel(page)
    if action == "add_line":
        form |= {"code-1": "F04", "qty-1": "2", "unit-1": "포"}
    assert _press(a, m, form, "confirm").status_code == 303
    assert set(_codes(a, m)) == {"C012"}


def test_a_refused_panel_step_keeps_the_pick(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    _load(a)
    (m,) = _paste(a)
    assert _step(a, m, "new", **_card(a, m)).status_code == 303
    form = _card(a, m) | {"panel-same_code": "C012"}

    res = _step(a, m, "later", name="들녘농원", code="", **form)

    assert res.status_code == 400
    assert _panel(res.content.decode()) == {"panel-same_code": "C012"}


def test_clearing_the_pick_forgets_it(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    _load(a)
    (m,) = _paste(a)
    assert _press(a, m, _card(a, m) | {"panel-other": "C012"}, "add_line").status_code == 303
    assert _press(a, m, _card(a, m), "add_line").status_code == 303
    page = _page(a, m)
    assert _panel(page) == {} and PICKED not in page


def test_slack_does_not_confirm_over_a_pick_that_is_not_applied(
    two_tenants: tuple[Seat, Seat],
) -> None:
    a, _ = two_tenants
    _load(a)
    (m,) = _paste(a)
    assert _step(a, m, "new", **_card(a, m)).status_code == 303
    assert _press(a, m, _card(a, m) | {"panel-same_code": "C012"}, "hold").status_code == 303

    with with_tenant(a.tenant):
        assert confirming.confirm_draft(m.pk, a.user, via="slack") == 1
    assert _codes(a, m) == []


def _next_order_offers(who: Seat, text: str = AGAIN) -> None:
    """같은 손님의 다음 주문이 방금 정한 거래처를 「같음」 한 번으로 받는다."""
    m = _paste(who, text)[-1]
    page = _page(who, m)
    assert "김영수(C012)와 같음" in page and "같은 보낸 이의 건이 C012 로 확정됨" in page


@pytest.mark.parametrize("step", ["", "new"])
def test_confirming_on_the_card_closes_the_proposal(
    two_tenants: tuple[Seat, Seat], step: str
) -> None:
    a, _ = two_tenants
    _load(a)
    (m,) = _paste(a, NEW)
    if step:
        assert _step(a, m, step, **_card(a, m)).status_code == 303
    pick = {"panel-same_code" if step else "panel-other": "C012"}

    assert _press(a, m, _card(a, m) | pick, "confirm").status_code == 303

    assert _states(a) == ["matched"]
    assert (_codes(a, m), _writes(a, m)) == (["C012"], 1)
    _next_order_offers(a)


@pytest.mark.parametrize("last", ["confirm", "skip"])
def test_the_proposal_is_settled_with_the_last_of_the_bundled_orders(
    two_tenants: tuple[Seat, Seat], last: str
) -> None:
    a, _ = two_tenants
    _load(a)
    first, second = _two(a)
    assert _press(a, first, _card(a, first) | {"panel-other": "C012"}, "confirm").status_code == 303
    assert _states(a) == ["proposed"]

    form = _card(a, second) | {"panel-other": "C012"}
    assert _press(a, second, form, last).status_code == 303

    assert _states(a) == ["matched" if last == "confirm" else "discarded"]
    _next_order_offers(a, HEAD + "[들녘농원] [오전 9:10] 석회고토 2포")


def test_a_pick_does_not_give_a_held_order_of_the_bundle_a_customer(
    two_tenants: tuple[Seat, Seat],
) -> None:
    a, _ = two_tenants
    _load(a)
    first, second = _two(a)
    assert _step(a, first, "new", **_card(a, first)).status_code == 303
    assert _press(a, first, _card(a, first), "confirm").status_code == 303  # 거래처 대기

    form = _card(a, second) | {"panel-same_code": "C012"}
    assert _press(a, second, form, "confirm").status_code == 303

    assert (_codes(a, first), _codes(a, second)) == ([""], ["C012"])
    assert _states(a) == ["draft"]


def test_dropped_lines_stay_out_when_confirm_is_pressed_again(
    two_tenants: tuple[Seat, Seat],
) -> None:
    a, _ = two_tenants
    _load(a)
    (m,) = _paste(a, PHONED + "\n석회고토 3포")
    pick = {"panel-other": "C007"}
    page = _press(a, m, _card(a, m, 0, 1) | pick, "confirm").content.decode()

    for _ in range(2):
        res = _press(a, m, _blocked(page) | pick, "confirm")
        page = res.content.decode()
        assert res.status_code == 400 and "품목 줄" in page
    assert (_state(a, m), _codes(a, m)) == ("pending", [])
    # 「줄 더하기」는 뺀 줄을 되살리지 않는다.
    assert _press(a, m, _blocked(page) | pick, "add_line").status_code == 303
    saved = _fresh(a, m).draft
    assert [x["raw"] for x in saved["lines"]] == [""]
    assert "상토 10포" in saved["note"] and "석회고토 3포" in saved["note"]
