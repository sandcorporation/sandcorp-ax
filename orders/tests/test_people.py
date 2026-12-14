"""한 거래처에 사람이 여럿인 대화(#472). AI 답을 정해 두고 대조만 본다.

DB·AI 를 쓰지 않는다.
"""

from __future__ import annotations

from typing import Any

import pytest

from orders.check import (
    MANY_SPEAKERS,
    Customer,
    Known,
    Product,
    Received,
    check,
    customer_of,
)
from orders.draft import Draft
from orders.pipeline import code_of
from orders.wordmap import Found, Hit

CUSTOMERS = (
    Customer("C01", "푸른마트", "김하늘", "010-0000-2001"),
    Customer("C02", "새벽상회", "이도윤", "010-0000-2002"),
    Customer("C03", "푸른마트 2호점", "", "010-0000-2003"),
)
PRODUCTS = (
    Product("W01", "흰색 비닐봉투 대", "500매", "박스"),
    Product("P05", "설탕", "15kg", "포"),
)
KNOWN = Known(
    customers=CUSTOMERS,
    products=PRODUCTS,
    words={"하얀거": Found((), (Hit("w-W01", "W01", "staff", None),), ())},
)
RECEIVED = Received(date="2026-12-14", at="2026-12-14 14:20")

CHANGED = "가게를 밝히지 않은 다른 사람이 수량을 고침"
TWICE = "두 사람이 수량을 따로 말함"


def at(quote: str, line: int, **extra: Any) -> dict[str, Any]:
    return {"line": line, "quote": quote, **extra}


def q(value: int, quote: str, line: int) -> dict[str, Any]:
    return {"value": value, "line": line, "quote": quote}


def row(code: str, said: str, line: int, **extra: Any) -> dict[str, Any]:
    return {"said": at(said, line), "code": code, "matches": [code], **extra}


def white(line: int, qty: tuple[int, str, int] | None, **extra: Any) -> dict[str, Any]:
    return row("W01", "하얀거", line, **({"qty": q(*qty)} if qty else {}), **extra)


def draft(text: str, case: dict[str, Any], *lines: dict[str, Any], **items: Any) -> Draft:
    full = {"first": 1, "last": text.count("\n") + 1, "kind": "order", **case}
    return check(text, full, {"lines": list(lines), **items}, KNOWN, RECEIVED)


def got(d: Draft) -> list[tuple[str | None, float | None]]:
    return [(x.code, x.qty) for x in d.lines]


def asked(d: Draft) -> list[str]:
    return [x.name for x in d.questions] + [a.name for x in d.lines for a in x.questions]


def header(*people: tuple[str, int]) -> list[dict[str, Any]]:
    return [at(name, line) for name, line in people]


# ── 1. 이름표에 상호가 든 사람 ──

BOSS = (
    "[푸른마트 박사장] [오후 2:10] 하얀거 5박스 주문할게요\n"
    "[푸른마트 이실장] [오후 2:15] 설탕도 2포 보내주세요"
)
BOSS_PEOPLE = header(("푸른마트 박사장", 1), ("푸른마트 이실장", 2))


@pytest.mark.parametrize("customer", ["푸른마트", "푸른마트 박사장"])
def test_name_tags_holding_the_store_name_are_one_store(customer: str) -> None:
    d = draft(
        BOSS,
        {"customer": at(customer, 1), "speakers": BOSS_PEOPLE, "sender": at("푸른마트 박사장", 1)},
        white(1, (5, "5박스", 1)),
        row("P05", "설탕", 2, qty=q(2, "2포", 2)),
    )
    assert (d.customer.code, d.customer.reason) == ("C01", "")
    assert got(d) == [("W01", 5), ("P05", 2)]
    assert asked(d) == []


def test_a_glued_name_tag_still_asks() -> None:
    d = draft(
        "[푸른마트박사장] 하얀거 5박스\n[이실장] 설탕 2포",
        {"speakers": header(("푸른마트박사장", 1), ("이실장", 2))},
        white(1, (5, "5박스", 1)),
        row("P05", "설탕", 2, qty=q(2, "2포", 2)),
    )
    assert (d.customer.code, d.customer.reason) == (None, MANY_SPEAKERS)


@pytest.mark.parametrize(
    ("tag", "code"),
    [("푸른마트 2호점 김점장", "C03"), ("푸른마트 김점장", "C01"), ("푸른마트 2호점", "C03")],
)
def test_the_longer_of_two_overlapping_names_wins(tag: str, code: str) -> None:
    case = {"first": 1, "last": 1, "kind": "order", "sender": at(tag, 1)}
    pick, _ = customer_of(f"[{tag}] 하얀거 5박스", case, KNOWN, RECEIVED)
    assert pick.code == code


def test_a_number_in_the_tag_is_kept() -> None:
    d = draft(
        "[푸른마트 2호점] 하얀거 5박스\n[푸른마트 2호점 이실장] 설탕 2포",
        {"sender": at("푸른마트 2호점", 1)},
        white(1, (5, "5박스", 1)),
        row("P05", "설탕", 2, qty=q(2, "2포", 2)),
    )
    assert (d.customer.code, d.customer.reason) == ("C03", "")


def test_two_store_names_in_one_tag_ask() -> None:
    case = {"first": 1, "last": 1, "kind": "order", "sender": at("새벽상회 푸른마트 김점장", 1)}
    pick, _ = customer_of("[새벽상회 푸른마트 김점장] 하얀거 5박스", case, KNOWN, RECEIVED)
    assert pick.code is None


def test_a_name_in_the_body_is_not_cut_down_to_a_shorter_store() -> None:
    case = {"first": 1, "last": 1, "kind": "order", "customer": at("푸른마트 3호점", 1)}
    pick, _ = customer_of("푸른마트 3호점입니다 하얀거 5박스", case, KNOWN, RECEIVED)
    assert pick.code is None


# ── 2. 같은 가게의 다른 사람이 고침 ──

SAME_STORE = (
    "[박민수] [오후 2:10] 푸른마트입니다 하얀거 50개 주문할게요\n"
    "[이영희] [오후 2:15] 저도 푸른마트인데요 하얀거 100개로 바꿔주세요"
)
TWO = header(("박민수", 1), ("이영희", 2))
SAME_STORE_CASE = {"customer": at("푸른마트", 1), "speakers": TWO, "sender": at("박민수", 1)}
FIXED = [at("바꿔주세요", 2, why="정정됨")]


def test_another_person_of_the_same_store_changes_the_order() -> None:
    d = draft(
        SAME_STORE,
        SAME_STORE_CASE,
        white(2, (100, "100개", 2), unit=at("개", 2, value="개"), before_qty=q(50, "50개", 1)),
        unused=FIXED,
    )
    assert (d.customer.code, d.customer.reason) == ("C01", "")
    assert [(x.code, x.qty_raw) for x in d.lines] == [("W01", 100)]
    assert [a.text for x in d.lines for a in x.questions if "사람" in a.text] == []


@pytest.mark.parametrize("text", [SAME_STORE, BOSS], ids=["본문에서 밝힘", "이름표"])
def test_the_item_read_gets_the_store_context(text: str) -> None:
    case = {"first": 1, "last": 2, "kind": "order", "customer": at("푸른마트", 1)}
    case["speakers"] = TWO if text == SAME_STORE else BOSS_PEOPLE
    assert code_of(text, case, KNOWN, RECEIVED) == "C01"


# ── 3. 가게를 밝히지 않은 다른 사람이 고침 ──

STRANGER = (
    "[박민수] [오후 2:10] 푸른마트입니다 하얀거 5박스 주문할게요\n"
    "[이영희] [오후 2:15] 아니다 10박스로 해주세요"
)
STRANGER_CASE = {"customer": at("푸른마트", 1), "speakers": TWO, "sender": at("박민수", 1)}


def test_a_stranger_changing_the_quantity_is_asked() -> None:
    d = draft(
        STRANGER,
        STRANGER_CASE,
        white(1, (10, "10박스", 2), before_qty=q(5, "5박스", 1)),
        unused=[at("아니다", 2, why="정정됨")],
    )
    assert d.customer.code == "C01"
    [line] = d.lines
    assert (line.qty, line.qty_reason) == (None, CHANGED)
    [question] = [a for a in line.questions if a.name == "qty"]
    assert question.options == ["5박스", "10박스"]
    assert "박민수 5박스" in question.text and "이영희 10박스" in question.text


def test_a_stranger_change_without_the_earlier_quantity_is_still_asked() -> None:
    d = draft(STRANGER, STRANGER_CASE, white(1, (10, "10박스", 2)))
    [line] = d.lines
    assert (line.qty, line.qty_reason) == (None, CHANGED)
    [question] = [a for a in line.questions if a.name == "qty"]
    assert question.options == []
    assert "「[박민수] [오후 2:10] 푸른마트입니다 하얀거 5박스 주문할게요」" in question.text


def test_the_item_read_keeps_the_only_named_store() -> None:
    case = {"first": 1, "last": 2, "kind": "order", **STRANGER_CASE}
    assert code_of(STRANGER, case, KNOWN, RECEIVED) == "C01"


# ── 그대로여야 하는 것 ──

TALK = (
    "> {hello}그거 있잖아요 몇박스 있어요?\n"
    "< 네 지금 20박스 있습니다\n"
    "> 그거 5박스 좀 주문할게요\n"
    "< 네 5박스 준비할게요\n"
    "> 아니다 10박스로 할게요"
)


@pytest.mark.parametrize("hello", ["푸른마트인데요 하얀거 ", "하얀거 "], ids=["상호", "상호 없음"])
def test_our_replies_in_between_are_no_change_by_another(hello: str) -> None:
    text = TALK.format(hello=hello)
    case = {"customer": at("푸른마트", 1)} if "푸른" in text else {}
    d = draft(text, case, white(1, (10, "10박스", 5), before_qty=q(5, "5박스", 3)))
    assert d.customer.code == ("C01" if case else None)
    assert got(d) == [("W01", 10)]


NAMED = (
    "[푸른마트] 하얀거 그거 있잖아요 몇박스 있어요?\n"
    "[김대리] 네 지금 20박스 있습니다\n"
    "[푸른마트] 그거 5박스 좀 주문할게요\n"
    "[김대리] 네 5박스 준비할게요\n"
    "[푸른마트] 아니다 10박스로 할게요"
)
NAMED_CASE = {
    "customer": at("푸른마트", 1),
    "sender": at("푸른마트", 1),
    "speakers": header(("푸른마트", 1), ("김대리", 2), ("푸른마트", 3), ("김대리", 4)),
}


def test_a_staff_member_in_the_middle_is_not_asked() -> None:
    d = draft(NAMED, NAMED_CASE, white(1, (10, "10박스", 5), before_qty=q(5, "5박스", 3)))
    assert (d.customer.code, got(d)) == ("C01", [("W01", 10)])
    assert asked(d) == []


def test_a_staff_member_saying_another_quantity_last_is_asked() -> None:
    d = draft(
        NAMED + "\n[김대리] 8박스만 가능합니다",
        NAMED_CASE,
        white(1, (8, "8박스", 6), before_qty=q(10, "10박스", 5)),
    )
    [line] = d.lines
    assert (line.qty, line.qty_reason) == (None, CHANGED)
    assert [a.options for a in line.questions if a.name == "qty"] == [["10박스", "8박스"]]


def test_two_named_people_of_one_store_changing_is_not_asked() -> None:
    text = "[푸른마트 박사장] 하얀거 50개\n[푸른마트 이실장] 아니다 하얀거 100개로 할게요"
    d = draft(
        text,
        {
            "customer": at("푸른마트", 1),
            "speakers": header(("푸른마트 박사장", 1), ("푸른마트 이실장", 2)),
        },
        white(2, (100, "100개", 2), before_qty=q(50, "50개", 1)),
        unused=[at("아니다", 2, why="정정됨")],
    )
    assert (d.customer.code, [x.qty_raw for x in d.lines]) == ("C01", [100])
    assert [a.text for x in d.lines for a in x.questions if "사람" in a.text] == []


ADDED = "[푸른마트 박사장] 하얀거 5박스\n[푸른마트 이실장] 하얀거 3박스 보내주세요"
ADDED_CASE = {
    "customer": at("푸른마트", 1),
    "speakers": header(("푸른마트 박사장", 1), ("푸른마트 이실장", 2)),
}


@pytest.mark.parametrize(
    ("line", "options"),
    [
        (white(2, (3, "3박스", 2), before_qty=q(5, "5박스", 1)), ["5박스", "3박스"]),
        (white(1, (3, "3박스", 2)), []),
        (white(2, (3, "3박스", 2)), []),
    ],
    ids=["앞 수량을 냄", "품목은 앞 줄", "뒤 줄만 냄"],
)
def test_two_orders_merged_into_one_are_asked(line: dict[str, Any], options: list[str]) -> None:
    d = draft(ADDED, ADDED_CASE, line)
    [asked_line] = d.lines
    assert (asked_line.qty, asked_line.qty_reason) == (None, TWICE)
    assert [a.options for a in asked_line.questions if a.name == "qty"] == [options]


def test_two_orders_read_as_two_lines_are_not_asked() -> None:
    d = draft(ADDED, ADDED_CASE, white(1, (5, "5박스", 1)), white(2, (3, "3박스", 2)))
    assert got(d) == [("W01", 5), ("W01", 3)]
    assert asked(d) == []


def test_another_items_quantity_is_not_compared() -> None:
    d = draft(
        "[박민수] 푸른마트입니다 하얀거 5박스\n[이영희] 설탕 2포 보내주세요",
        {"customer": at("푸른마트", 1), "speakers": TWO},
        white(1, (5, "5박스", 1)),
    )
    assert got(d) == [("W01", 5)]
    assert [a.text for x in d.lines for a in x.questions] == []


def test_two_stores_in_one_case_still_ask() -> None:
    d = draft(
        "[푸른마트 박사장] 하얀거 5박스\n[새벽상회 이실장] 설탕 2포",
        {"speakers": header(("푸른마트 박사장", 1), ("새벽상회 이실장", 2))},
        white(1, (5, "5박스", 1)),
        row("P05", "설탕", 2, qty=q(2, "2포", 2)),
    )
    assert (d.customer.code, d.customer.reason) == (None, MANY_SPEAKERS)
    assert d.customer.candidates == ["C01", "C02"]
    assert (
        code_of(
            "[푸른마트 박사장] 하얀거 5박스\n[새벽상회 이실장] 설탕 2포",
            {
                "first": 1,
                "last": 2,
                "speakers": header(("푸른마트 박사장", 1), ("새벽상회 이실장", 2)),
            },
            KNOWN,
            RECEIVED,
        )
        == ""
    )


# ── 리뷰: 고치는 말이 아닌 「정정됨」 ──


@pytest.mark.parametrize(
    ("text", "said"),
    [("하얀거 3박스 보내주세요", 1), ("하얀거", 2), ("3박스", 1)],
    ids=["품목·수량까지", "품목만", "수량만"],
)
def test_a_correction_overlapping_the_item_or_quantity_is_none(text: str, said: int) -> None:
    d = draft(ADDED, ADDED_CASE, white(said, (3, "3박스", 2)), unused=[at(text, 2, why="정정됨")])
    [line] = d.lines
    assert (line.qty, line.qty_reason) == (None, TWICE)


@pytest.mark.parametrize(
    "second",
    [
        "[푸른마트 이실장] 설탕은 아니다 3포\n[푸른마트 이실장] 하얀거 3박스 보내주세요",
        "[푸른마트 이실장] 설탕은 아니다 3포, 하얀거 3박스 보내주세요",
    ],
    ids=["다른 줄", "같은 줄"],
)
def test_a_correction_of_another_item_is_none(second: str) -> None:
    last = second.count("\n") + 2
    d = draft(
        "[푸른마트 박사장] 하얀거 5박스, 설탕 2포\n" + second,
        ADDED_CASE,
        white(1, (3, "3박스", last)),
        row("P05", "설탕", 2, qty=q(3, "3포", 2)),
        unused=[at("아니다", 2, why="정정됨")],
    )
    [white_line] = [x for x in d.lines if x.code == "W01"]
    assert (white_line.qty, white_line.qty_reason) == (None, TWICE)


# ── 리뷰: 붙여 쓴 더 긴 상호 ──


@pytest.mark.parametrize("customer", [None, "푸른마트 2호점장", "푸른마트"])
def test_a_glued_longer_name_is_not_cut_to_the_shorter_store(customer: str | None) -> None:
    tag = "푸른마트 2호점장"
    case = {"first": 1, "last": 1, "kind": "order", "sender": at(tag, 1)}
    if customer:
        case["customer"] = at(customer, 1)
    pick, _ = customer_of(f"[{tag}] 하얀거 5박스", case, KNOWN, RECEIVED)
    assert pick.code is None


# ── 리뷰: 본문에서만 거래처를 밝힌 사람 ──

REFERRED = (
    "[박민수] 푸른마트입니다 하얀거 5박스\n[이영희] 푸른마트 소개로 연락드려요 설탕 2포 보내주세요"
)


def test_a_new_item_by_a_person_naming_the_store_in_the_body_asks() -> None:
    d = draft(
        REFERRED,
        SAME_STORE_CASE,
        white(1, (5, "5박스", 1)),
        row("P05", "설탕", 2, qty=q(2, "2포", 2)),
    )
    assert (d.customer.code, d.customer.reason) == (None, MANY_SPEAKERS)


def test_an_added_line_of_the_same_item_by_that_person_asks() -> None:
    d = draft(
        "[박민수] 푸른마트입니다 하얀거 5박스\n[이영희] 푸른마트 소개예요 하얀거 3박스",
        SAME_STORE_CASE,
        white(1, (5, "5박스", 1)),
        white(2, (3, "3박스", 2)),
    )
    assert (d.customer.code, d.customer.reason) == (None, MANY_SPEAKERS)


def test_changing_the_same_item_without_the_earlier_quantity_is_one_store() -> None:
    d = draft(SAME_STORE, SAME_STORE_CASE, white(2, (100, "100개", 2)), unused=FIXED)
    assert (d.customer.code, d.customer.reason) == ("C01", "")


# ── 리뷰: 어느 쪽 수인지 모르는 줄은 단위를 배우지 않는다 ──


@pytest.mark.parametrize(
    ("text", "case"),
    [
        ("[박민수] 푸른마트입니다 하얀거 5가마니\n[이영희] 아니다 10가마니로", STRANGER_CASE),
        ("[푸른마트 박사장] 하얀거 5가마니\n[푸른마트 이실장] 하얀거 10가마니", ADDED_CASE),
    ],
    ids=["밝히지 않은 사람", "두 사람"],
)
def test_a_held_line_has_no_written_quantity(text: str, case: dict[str, Any]) -> None:
    d = draft(text, case, white(1, (10, "10가마니", 2), before_qty=q(5, "5가마니", 1)))
    [line] = d.lines
    assert (line.qty, line.qty_raw) == (None, None)


# ── 리뷰: 밝히지 않은 뒷사람의 건 ──


def test_the_unnamed_second_order_asks_the_store() -> None:
    d = draft(
        "[박민수] 푸른마트입니다 하얀거 5박스\n[이영희] 설탕 2포 보내주세요",
        {
            "first": 2,
            "last": 2,
            "speakers": header(("이영희", 2)),
            "sender": at("이영희", 2),
        },
        row("P05", "설탕", 2, qty=q(2, "2포", 2)),
    )
    assert d.customer.code is None
    assert "customer" in [x.name for x in d.questions]
    assert got(d) == [("P05", 2)]


# ── 앞 수량(before_qty)이 없는 답 ──


def quantity_question(d: Draft, code: str = "W01") -> tuple[str, list[str], str]:
    [line] = [x for x in d.lines if x.code == code]
    [question] = [a for a in line.questions if a.name == "qty"]
    return question.text, question.options, question.reply


def test_the_earlier_line_is_shown_when_no_earlier_quantity_is_given() -> None:
    d = draft(ADDED, ADDED_CASE, white(2, (3, "3박스", 2)))
    assert quantity_question(d) == (
        "「[푸른마트 박사장] 하얀거 5박스」 → 푸른마트 이실장 3박스. 수량이 몇인가요?",
        [],
        "몇 개 필요하세요?",
    )


@pytest.mark.parametrize(
    ("case", "items"),
    [
        ({}, {"unused": [at("5박스", 1, why="정정됨")]}),
        ({"unused": [at("하얀거 5박스", 1, why="모름")]}, {}),
        ({"notes": [at("5박스", 1)]}, {}),
    ],
    ids=["품목 읽기의 unused", "건 읽기의 unused", "비고"],
)
def test_an_earlier_quantity_anywhere_in_the_answer_is_offered(
    case: dict[str, Any], items: dict[str, Any]
) -> None:
    d = draft(ADDED, {**ADDED_CASE, **case}, white(2, (3, "3박스", 2)), **items)
    assert quantity_question(d) == (
        "푸른마트 박사장 5박스 → 푸른마트 이실장 3박스. 어느 수량인가요?",
        ["5박스", "3박스"],
        "5박스, 3박스 가운데 어느 수량인가요?",
    )


@pytest.mark.parametrize(
    ("first", "quote"),
    [
        ("하얀거 주세요, 설탕 2포", "2포"),
        ("하얀거 말고 설탕 2포", "설탕 2포"),
        ("하얀거 5박스 아니 6박스", "6박스"),
        ("2포 하얀거 주세요", "2포"),
    ],
    ids=["쉼표 뒤", "다른 품목", "다른 수 뒤", "품목 앞의 수"],
)
def test_a_quantity_not_right_after_the_item_is_not_offered(first: str, quote: str) -> None:
    text = f"[푸른마트 박사장] {first}\n[푸른마트 이실장] 하얀거 3박스 보내주세요"
    d = draft(text, ADDED_CASE, white(2, (3, "3박스", 2)), unused=[at(quote, 1, why="모름")])
    assert quantity_question(d)[1] == []


def test_a_stranger_change_offers_the_earlier_quantity_from_the_answer() -> None:
    d = draft(
        STRANGER,
        STRANGER_CASE,
        white(1, (10, "10박스", 2)),
        unused=[at("5박스", 1, why="정정됨")],
    )
    assert quantity_question(d)[1] == ["5박스", "10박스"]


# ── 말한 사람을 상호를 뗀 말로 낸 답 ──

SHORT = header(("박사장", 1), ("이실장", 2))


def test_names_cut_from_the_tags_are_one_store() -> None:
    d = draft(
        BOSS,
        {"customer": at("푸른마트", 1, code="C01"), "speakers": SHORT},
        {"said": at("하얀거", 1), "code": None, "matches": ["W01"], "qty": q(5, "5박스", 1)},
        row("P05", "설탕", 2, qty=q(2, "2포", 2)),
    )
    assert (d.customer.code, d.customer.reason) == ("C01", "")
    assert got(d) == [("W01", 5), ("P05", 2)]
    assert asked(d) == []


def test_a_change_by_names_cut_from_the_tags_asks_only_the_unit() -> None:
    d = draft(
        "[푸른마트 박사장] 하얀거 50개\n[푸른마트 이실장] 아니다 하얀거 100개로 할게요",
        {"customer": at("푸른마트", 1), "speakers": SHORT},
        white(2, (100, "100개", 2), before_qty=q(50, "50개", 1)),
        unused=[at("아니다", 2, why="정정됨")],
    )
    [line] = d.lines
    assert (d.customer.code, line.qty_raw) == ("C01", 100)
    assert [a.text for a in line.questions] == ["「개」를 박스(으)로 바꾸는 법을 모름"]


@pytest.mark.parametrize(
    ("extra", "text", "options"),
    [
        (
            {"before_qty": q(5, "5박스", 1)},
            "푸른마트 박사장 5박스 → 푸른마트 이실장 3박스. 어느 수량인가요?",
            ["5박스", "3박스"],
        ),
        (
            {},
            "「[푸른마트 박사장] 하얀거 5박스」 → 푸른마트 이실장 3박스. 수량이 몇인가요?",
            [],
        ),
    ],
    ids=["앞 수량을 냄", "앞 수량이 없음"],
)
def test_two_orders_by_names_cut_from_the_tags(
    extra: dict[str, Any], text: str, options: list[str]
) -> None:
    case = {"customer": at("푸른마트", 1), "speakers": SHORT}
    d = draft(ADDED, case, white(2, (3, "3박스", 2), **extra))
    assert d.customer.code == "C01"
    assert quantity_question(d)[:2] == (text, options)


SECOND = "[푸른마트 2호점 박사장] 하얀거 5박스\n[푸른마트 2호점 이실장] 설탕 2포"


@pytest.mark.parametrize(
    "case",
    [{"customer": at("푸른마트 2호점", 1), "speakers": SHORT}, {"sender": at("박사장", 1)}],
    ids=["말한 사람", "보낸 사람"],
)
def test_a_name_cut_from_a_tag_takes_the_longer_store(case: dict[str, Any]) -> None:
    d = draft(SECOND, case, white(1, (5, "5박스", 1)), row("P05", "설탕", 2, qty=q(2, "2포", 2)))
    assert (d.customer.code, d.customer.reason) == ("C03", "")


@pytest.mark.parametrize("second", ["이실장", "박사장"])
def test_tags_of_two_stores_are_still_asked(second: str) -> None:
    d = draft(
        f"[푸른마트 박사장] 하얀거 5박스\n[새벽상회 {second}] 설탕 2포",
        {"customer": at("푸른마트", 1), "speakers": header(("박사장", 1), (second, 2))},
        white(1, (5, "5박스", 1)),
        row("P05", "설탕", 2, qty=q(2, "2포", 2)),
    )
    assert (d.customer.code, d.customer.reason) == (None, MANY_SPEAKERS)


@pytest.mark.parametrize(
    "line",
    [
        "[박민수] (푸른마트 박사장 부탁) 하얀거 5박스",
        "박민수 [푸른마트 박사장 부탁] 하얀거 5박스",
        "박민수 푸른마트 박사장 하얀거 5박스",
        "[푸른마트박사장] 하얀거 5박스",
        "[푸른마트, 박사장] 하얀거 5박스",
    ],
    ids=["본문의 괄호", "이름 뒤의 괄호", "괄호 없음", "붙여 쓴 상호", "이름표에 기호"],
)
def test_a_name_is_widened_only_inside_a_tag_at_the_head_of_the_line(line: str) -> None:
    case = {"first": 1, "last": 1, "kind": "order", "sender": at("박사장", 1)}
    pick, _ = customer_of(line, case, KNOWN, RECEIVED)
    assert pick.code is None
