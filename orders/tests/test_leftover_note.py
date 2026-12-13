"""어느 칸에도 들어가지 못한 글은 비고에 남는다(#335). DB·네트워크 없음."""

from __future__ import annotations

import pytest

from orders import parser as P
from orders.tests.test_parser_quantity import PRICE_LISTS, VAGUE


def _ref(who: str) -> P.Reference:
    customers = [{"code": "C001", "name": "가나상회", "contact": "김하나"}]
    return P.reference_from_dict(
        {"products": PRICE_LISTS[who], "vague": VAGUE, "customers": customers}
    )


@pytest.mark.parametrize(
    ("who", "text", "note"),
    [
        ("office", "볼펜 10EA 지우개 총무팀", "지우개 총무팀"),
        ("office", "볼펜 10EA 지우개 김대리 앞으로", "지우개 김대리 앞으로"),
        ("office", "가나상회 복사지 3박스 총무팀", "총무팀"),
        ("office", "가나상회 볼펜 10EA 검정", "검정"),
        ("office", "복사지 3박스 조심히 내려 주세요", "조심히 내려 주세요"),
        ("agri", "고토 5포 창고 열쇠는 문 위에 있어요", "창고 열쇠는 문 위에 있어요"),
        ("agri", "원예용 상토 5포", "원예용"),
        # 때 말은 전처럼 뽑고, 나머지만 덧붙인다
        ("office", "복사지 3박스 내일까지 총무팀", "내일까지 / 총무팀"),
        # 품목이 한 줄에 하나씩인 글의 모르는 품목 줄도 비고에 남는다
        ("agri", "상토 10포\n고토 5포\n부직포", "부직포"),
    ],
)
def test_words_that_fit_no_box_stay_in_the_note(who: str, text: str, note: str) -> None:
    assert P.parse(_ref(who), text, today="2026-12-12").note == note


@pytest.mark.parametrize(
    "text",
    [
        "가나상회 복사지 3박스",
        "복사지 3박스 부탁드려요",
        "복사지 3박스 보내주세요",
        "복사지를 3박스만 주문합니다",
        "안녕하세요 복사지 3박스 좀 부탁합니다 감사합니다",
        "복사지 3박스랑 볼펜 10EA도 넣어 주세요",
        "1) 복사지 3박스 2) 볼펜 10EA",
        "가나상회 김하나 010-0000-0000 복사지 3박스",
        "비료 3박스",
    ],
)
def test_words_already_in_a_box_leave_the_note_empty(text: str) -> None:
    ref = P.reference_from_dict(
        {
            "products": PRICE_LISTS["office"],
            "vague": VAGUE,
            "customers": [
                {"code": "C001", "name": "가나상회", "contact": "김하나", "phone": "010-0000-0000"}
            ],
        }
    )
    assert P.parse(ref, text, today="2026-12-12").note == ""


def test_the_words_of_a_blank_line_are_not_repeated_in_the_note() -> None:
    draft = P.parse(_ref("office"), "볼펜 10EA 지우개", today="2026-12-12")
    assert [line.code for line in draft.lines] == ["B1", None]
    assert draft.note == ""


def test_an_address_stays_whole_in_the_note() -> None:
    text = "석회고토 11포 보내주세요. 주소는 가람면 가람길 12-3 입니다"
    draft = P.parse(_ref("agri"), text, today="2026-12-12")
    assert [(line.code, line.qty) for line in draft.lines] == [("G1", 11)]
    assert "가람면 가람길 12-3" in draft.note
