"""곳이 둘 이상으로 보이는데 수량이 하나면 「곳마다」인지 「합쳐서」인지 묻는다(#357)."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from orders import parser as P
from orders.tests.test_parser_quantity import PRICE_LISTS, VAGUE

TODAY = "2026-12-12"
CUSTOMERS = [{"code": "C001", "name": "박말순"}, {"code": "C002", "name": "편옥자"}]
REF = P.reference_from_dict(
    {"products": PRICE_LISTS["agri"], "vague": VAGUE, "customers": CUSTOMERS}
)


def _read(text: str) -> P.Reading:
    return P.read(REF, text, TODAY)


def _places(text: str) -> list[str]:
    return next((list(a.words) for a in _read(text).asks if a.kind == "places"), [])


def _qtys(text: str) -> list[Any]:
    return [line.qty for line in _read(text).lines]


# 이슈·설계의 예문과 이름이 놓일 수 있는 여러 자리: (글, 곳 수)
ASKED = [
    ("상토 10포 3층 회의실, 휴게실", 2),
    ("상토 10포 302호 A동, B동", 2),
    ("상토 10포 본관 별관 3층", 2),
    ("상토 10포 본관, 별관 3층", 2),
    ("상토 10포 김과장, 본관 3층", 2),
    ("상토 10포 2층 회의실, 3층 로비, 5층 탕비실", 3),
    ("상토 10포 2층, 3층, 5층", 3),
    ("상토 10포 2,3층", 2),
    ("상토 10포 9, 10층", 2),
    ("상토 10포 301~303호", 3),
    ("상토 10포 101,102,103호에", 3),
    ("상토 10포 3층 회의실, 휴게실, 로비", 3),
    ("상토 10포 2층 회의실, 휴게실, 3층 로비", 3),
    ("상토 10포 3층(회의실, 휴게실)", 2),
    ("상토 10포 3층 회의실이랑 휴게실로 보내주세요", 2),
    ("상토 10포 3층 회의실 휴게실", 2),
    ("상토 10포 회의실, 휴게실 (3층)", 2),
    ("상토 10포\n3층\n회의실\n휴게실", 2),
    ("상토 10포 본관, 별관", 2),
    ("상토 10포 A동 B동", 2),
    ("상토 10포 302호 A동, 302호 B동", 2),
    ("상토 10포 본관 사무실 3층, 별관 사무실 3층", 2),
    ("상토 10포 본관(3층), 별관(3층)", 2),
    ("상토 10포 본관-3층, 별관-3층", 2),
    ("상토 10포\n본관\n3층\n별관\n3층", 2),
    ("상토 10포 지하 1층, 1층", 2),
    ("상토 10포 1 그리고 2층", 2),
    ("상토 10포 지하1 그리고 1층", 2),
    ("상토 10포 본관3 별관3층", 2),
    ("상토 10포 1층 로비랑 4층 창고", 2),
    ("상토 10포 501호 및 601호", 2),
    ("상토 10포 1층, 지하", 2),
    ("상토 10포 본점과 강남점", 2),
    ("상토 10포 서울 지점이랑 부산 지점", 2),
    ("상토 10포 본사 부산공장", 2),
    ("상토 10포 총무팀 / 탕비실", 2),
    ("본관, 별관 3층 상토 10포", 2),
]


@pytest.mark.parametrize(("text", "count"), ASKED, ids=[t for t, _ in ASKED])
def test_two_places_are_asked_and_the_quantity_stays(text: str, count: int) -> None:
    assert len(_places(text)) == count, _places(text)
    assert _qtys(text) == [10]


@pytest.mark.parametrize(
    "text",
    [
        "상토 10포 3층",
        "상토 10포 3층 김과장",
        "상토 10포 김과장",
        "상토 10포 본관 3층",
        "상토 10포 본관 3층 사무실",
        "상토 10포 본관, 3층 302호",
        "상토 10포 101동 302호",
        "상토 10포 101-1201호",
        "상토 10포 지하 1층",
        "상토 10포 지하1층, 지하 1층",
        "상토 10포 중앙로 12, 3층",
        "상토 10포 문화길 5-1 2층",
        "상토 10포 진보면 진안리 12-3, 2층",
        "상토 10포 3층으로 보내주세요. 3층 사무실이에요",
        "상토 10포 내일, 본관 3층",
        "상토 10포 안녕하세요, 사무실 3층",
        "상토 10포 주소는 302호",
        "상토 10포 3층, 문 앞에 두세요",
        "상토 10포 3층 사무실, 010-1234-5678",
        "박말순, 본관 3층 상토 10포",
        "상토 10포 총무팀 김과장",
        "상토 3층에 10포, 비료 3층에 5포",
        "상토 10포 점심 전에 본점으로",
        "상토 10포 창고 열쇠는 문 위에 있어요",
        "상토 2층에 10포, 비료 3층에 5포",
        "상토 10포 2층, 비료 5포 3층",
        "상토 10포 A4 3층으로",
        # 쉼표 든 수의 000 과 띄어 쓴 「호미」「호스」는 호수가 아니다
        "상토 1,000 호미 5개",
        "볼펜 1,000 호치키스 5개",
        "상토 10 호미 2,000 호스",
        "행복상사 3층입니다\n상토 10포\n3층으로 보내주세요",
        "상토 10포 별관 302호로요. 문 앞에 두시고 302호 벨 눌러 주세요",
    ],
)
def test_one_place_is_not_asked(text: str) -> None:
    assert _places(text) == []


@pytest.mark.parametrize("text", ["상토 301, 302호", "상토 10,301호", "상토 10포씩 2층, 3층"])
def test_unreadable_quantity_stays_empty(text: str) -> None:
    lines = _read(text).lines
    assert lines and all(line.qty is None for line in lines)


def test_dong_and_ho_are_one_place_each() -> None:
    # 「101동」·「B-101」이 줄로도 읽히는 것은 전부터다 — 그 줄은 품목·단위에 막힌다
    assert _places("상토 10포 101동 302호, 103동 405호") == ["101동 302호", "103동 405호"]
    assert _places("상토 10포 B-101 B-102호") == ["B-101호", "B-102호"]


def test_places_are_named_for_the_card() -> None:
    assert _places("상토 10포 2층 회의실, 3층 로비, 5층 탕비실") == [
        "2층 회의실",
        "3층 로비",
        "5층 탕비실",
    ]


@pytest.mark.parametrize(
    ("text", "names"),
    [
        ("상토 10포 1층 로비랑 4층 창고", ["1층 로비", "4층 창고"]),
        ("상토 10포 501호 및 601호", ["501호", "601호"]),
        ("10포씩 301,302호", ["301호", "302호"]),
        ("복사지 3박스씩 2층 3층 4층에", ["2층", "3층", "4층"]),
        ("상토 301,302호 10포", ["301호", "302호"]),
    ],
)
def test_a_joining_word_is_not_part_of_the_name(text: str, names: list[str]) -> None:
    assert _places(text) == names


def test_numbered_factories_leave_a_change_without_a_quantity() -> None:
    draft = P.parse(REF, "상토 8포 말고 제1공장, 제2공장", today=TODAY)
    assert (draft.kind, draft.lines[0].qty) == ("change", None)


def test_item_text_keeps_every_place() -> None:
    text = "상토 10포 2층 회의실, 3층 로비, 5층 탕비실"
    assert _read(text).lines[0].line_text == text


def test_change_text_with_two_places_still_leaves_the_quantity_empty() -> None:
    draft = P.parse(REF, "[편옥자] 상토 10포로 변경해 주세요 본관, 별관 3층", today=TODAY)
    assert draft.kind == "change" and draft.lines[0].qty is None


# ── 곱하기 ────────────────────────────────────────────────────────────────────────────────

THREE = "상토 10포 2층 회의실, 3층 로비, 5층 탕비실"


def _draft(text: str = THREE, answer: str = "each") -> P.Draft:
    draft = P.parse(REF, text, sender="박말순", today=TODAY)
    ask = draft.places_ask
    assert ask is not None
    ask.answer = answer
    return draft


@pytest.mark.parametrize(("answer", "total"), [("each", 30), ("total", 10)])
def test_ledger_gets_the_multiplied_quantity_and_the_cell_stays(answer: str, total: int) -> None:
    draft = _draft(answer=answer)
    got = P.confirm(REF, draft, P.State())
    assert [row.qty for row in got.added] == [total]
    assert [line.qty for line in draft.lines] == [10]


def test_saving_and_confirming_again_does_not_multiply_twice() -> None:
    draft = _draft()
    for _ in range(3):
        draft = P.draft_from_dict(P.draft_to_dict(draft))
    assert [row.qty for row in P.confirm(REF, draft, P.State()).added] == [30]


@pytest.mark.parametrize(("answer", "duplicated"), [("each", True), ("total", False)])
def test_duplicates_compare_the_multiplied_quantity(answer: str, duplicated: bool) -> None:
    ledger = P.confirm(REF, _draft(), P.State()).added
    miss = P.validate(REF, _draft(answer=answer), ledger)
    assert any(m["field"] == "line0.dup" for m in miss) is duplicated


def test_unit_memory_counts_the_quantity_of_one_place() -> None:
    ref = P.reference_from_dict({"products": PRICE_LISTS["office"], "customers": CUSTOMERS})
    draft = P.parse(ref, "볼펜 10자루 본관, 별관 3층", sender="박말순", today=TODAY)
    assert draft.places_ask is not None
    draft.places_ask.answer = "each"
    draft.lines[0].qty, draft.lines[0].unit = 1, "EA"  # 사람이 환산을 정했다
    got = P.confirm(ref, draft, P.State())
    assert [row.qty for row in got.added] == [2]
    assert [memo.ratio for memo in got.state.unit_memory.values()] == [0.1]


def test_multiplied_quantity_too_big_for_the_ledger_is_blocked() -> None:
    draft = _draft()
    draft.lines[0].qty = 500_000_000
    assert any(m["field"] == "line0.qty" for m in P.validate(REF, draft))


def test_order_turned_into_a_change_still_asks_and_multiplies() -> None:
    draft = P.parse(REF, "상토 10포 본관, 별관 3층", sender="박말순", today=TODAY)
    old = P.Row("K1", TODAY, customer_code="C001", code="M05", qty=5, unit="포")
    state = P.State(ledger=[old], handoffs=[], unit_memory={}, seq=1)
    P.set_kind(REF, draft, "change", state.ledger)
    draft.selected_links = ["K1"]
    assert any(m["field"] == "ask.places" for m in P.validate(REF, draft, state.ledger))
    assert draft.places_ask
    draft.places_ask.answer = "each"
    assert P.confirm(REF, draft, state).changed[0].qty == 20


def test_unanswered_places_block_confirm() -> None:
    draft = _draft(answer="")
    msgs = [m["msg"] for m in P.validate(REF, draft) if m["field"] == "ask.places"]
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
    assert [P.ordered_qty(draft, line) for line in draft.lines] == totals
    again = P.draft_from_dict(P.draft_to_dict(draft))
    assert [P.ordered_qty(again, line) for line in again.lines] == totals
    assert [row.qty for row in P.confirm(REF, again, P.State()).added] == totals


def test_a_line_added_by_hand_is_not_multiplied() -> None:
    draft = _draft()
    draft.lines.append(P.Line(code="F04", qty=5, unit="포"))
    assert [P.ordered_qty(draft, line) for line in draft.lines] == [30, 5]


def test_total_multiplies_no_line() -> None:
    draft = _draft("상토 10포 2층, 3층\n고토 5포", answer="total")
    assert [P.ordered_qty(draft, line) for line in draft.lines] == [10, 5]


def test_a_draft_saved_before_the_question_counts_the_places_of_its_lines() -> None:
    draft = _draft("상토 10포 2층, 3층\n고토 5포")
    lines = [replace(line, places=1) for line in draft.lines]
    lines.append(P.Line(code="F04", qty=1, unit="포"))  # 손으로 더한 줄
    P.share_places(lines, _read(draft.text))
    assert [line.places for line in lines] == [2, 1, 1]
