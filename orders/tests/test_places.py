"""옛 초안의 「곳마다」 물음(#357): 답대로 곱해 확인한다. 초안은 저장한 dict."""

from __future__ import annotations

import pytest

from orders import catalog, confirming
from orders import draft as drafting
from orders import ledger as books
from orders.tests import stored
from orders.tests.stored import PRICE_LISTS, VAGUE

TODAY = "2026-12-12"
CUSTOMERS = [{"code": "C001", "name": "박말순"}, {"code": "C002", "name": "편옥자"}]
REF = catalog.reference_from_dict(
    {"products": PRICE_LISTS["agri"], "vague": VAGUE, "customers": CUSTOMERS}
)


# ── 곱하기 ────────────────────────────────────────────────────────────────────────────────

THREE = "상토 10포 2층 회의실, 3층 로비, 5층 탕비실"


def _draft(text: str = THREE, answer: str = "each") -> drafting.Draft:
    draft = stored.draft(REF, text, sender="박말순", today=TODAY)
    ask = draft.places_ask
    assert ask is not None
    ask.answer = answer
    return draft


@pytest.mark.parametrize(("answer", "total"), [("each", 30), ("total", 10)])
def test_ledger_gets_the_multiplied_quantity_and_the_cell_stays(answer: str, total: int) -> None:
    draft = _draft(answer=answer)
    got = confirming.confirm(REF, draft, confirming.State())
    assert [row.qty for row in got.added] == [total]
    assert [line.qty for line in draft.lines] == [10]


def test_saving_and_confirming_again_does_not_multiply_twice() -> None:
    draft = _draft()
    for _ in range(3):
        draft = drafting.draft_from_dict(drafting.draft_to_dict(draft))
    assert [row.qty for row in confirming.confirm(REF, draft, confirming.State()).added] == [30]


@pytest.mark.parametrize(("answer", "duplicated"), [("each", True), ("total", False)])
def test_duplicates_compare_the_multiplied_quantity(answer: str, duplicated: bool) -> None:
    ledger = confirming.confirm(REF, _draft(), confirming.State()).added
    miss = confirming.validate(REF, _draft(answer=answer), ledger)
    assert any(m["field"] == "line0.dup" for m in miss) is duplicated


def test_unit_memory_counts_the_quantity_of_one_place() -> None:
    ref = catalog.reference_from_dict({"products": PRICE_LISTS["office"], "customers": CUSTOMERS})
    draft = stored.draft(ref, "볼펜 10자루 본관, 별관 3층", sender="박말순", today=TODAY)
    assert draft.places_ask is not None
    draft.places_ask.answer = "each"
    draft.lines[0].qty, draft.lines[0].unit = 1, "EA"  # 사람이 환산을 정했다
    got = confirming.confirm(ref, draft, confirming.State())
    assert [row.qty for row in got.added] == [2]
    assert [memo.ratio for memo in got.state.unit_memory.values()] == [0.1]


def test_multiplied_quantity_too_big_for_the_ledger_is_blocked() -> None:
    draft = _draft()
    draft.lines[0].qty = 500_000_000
    assert any(m["field"] == "line0.qty" for m in confirming.validate(REF, draft))


def test_order_turned_into_a_change_still_asks_and_multiplies() -> None:
    draft = stored.draft(REF, "상토 10포 본관, 별관 3층", sender="박말순", today=TODAY)
    old = books.Row("K1", TODAY, customer_code="C001", code="M05", qty=5, unit="포")
    state = confirming.State(ledger=[old], handoffs=[], unit_memory={}, seq=1)
    confirming.set_kind(REF, draft, "change", state.ledger)
    draft.selected_links = ["K1"]
    assert any(m["field"] == "ask.places" for m in confirming.validate(REF, draft, state.ledger))
    assert draft.places_ask
    draft.places_ask.answer = "each"
    assert confirming.confirm(REF, draft, state).changed[0].qty == 20


def test_unanswered_places_block_confirm() -> None:
    draft = _draft(answer="")
    msgs = [m["msg"] for m in confirming.validate(REF, draft) if m["field"] == "ask.places"]
    assert msgs == ["수량(2층 회의실·3층 로비·5층 탕비실 곳마다인지)"]


# 곱하기는 그 줄 원문에 적힌 곳만 센다(#357 리뷰)
OWN = [
    ("상토 10포 2층, 3층\n고토 5포", [20, 5]),
    ("상토 10포 2층, 3층\n고토 5포 4층", [20, 5]),
    ("상토 10포 3층, 5층\n고토 5포 창고", [20, 5]),
    ("고토 5포\n상토 10포 본관, 별관", [5, 20]),
    ("상토 10포 본관, 별관, 고토 5포 본관", [20, 5]),
    # 한 줄에 곳이 붙은 품목과 없는 품목이 섞이면 모든 줄(#428)
    ("상토 10포 본관 별관 각각, 고토 5포", [20, 10]),
    # 곳이 따로 한 줄이면 어느 품목의 것인지 알 수 없어 모든 줄에 곱한다
    ("상토 10포, 고토 5포\n2층, 3층", [20, 10]),
    ("2층, 3층\n상토 10포\n고토 5포", [20, 10]),
]


@pytest.mark.parametrize(("text", "totals"), OWN, ids=[t for t, _ in OWN])
def test_each_place_multiplies_only_the_line_that_names_it(text: str, totals: list[int]) -> None:
    draft = _draft(text)
    assert [books.ordered_qty(draft, line) for line in draft.lines] == totals
    again = drafting.draft_from_dict(drafting.draft_to_dict(draft))
    assert [books.ordered_qty(again, line) for line in again.lines] == totals
    assert [row.qty for row in confirming.confirm(REF, again, confirming.State()).added] == totals


def test_a_line_added_by_hand_is_not_multiplied() -> None:
    draft = _draft()
    draft.lines.append(drafting.Line(code="F04", qty=5, unit="포"))
    assert [books.ordered_qty(draft, line) for line in draft.lines] == [30, 5]


def test_total_multiplies_no_line() -> None:
    draft = _draft("상토 10포 2층, 3층\n고토 5포", answer="total")
    assert [books.ordered_qty(draft, line) for line in draft.lines] == [10, 5]
