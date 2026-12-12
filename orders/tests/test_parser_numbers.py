"""주문 글의 숫자 가리기(#293·#294) — 두 단가표 예. DB·네트워크 없음."""

from __future__ import annotations

import pytest

from orders import parser as P

PRICE_LISTS = {
    "agri": [
        {"code": "F1", "name": "들찬 복합비료 21-17-17", "spec": "20kg", "unit": "포"},
        {"code": "M1", "name": "멀칭비닐", "spec": "0.02 x 120", "unit": "롤"},
    ],
    "office": [
        {"code": "P1", "name": "복사지", "spec": "A4 80g", "unit": "박스"},
        {"code": "W1", "name": "생수", "spec": "500ml", "unit": "병"},
        {"code": "B1", "name": "볼펜", "spec": "0.5", "unit": "EA"},
        {"code": "C1", "name": "클립", "spec": "100", "unit": "통"},
        {"code": "G1", "name": "종이컵", "spec": "1000개", "unit": "박스"},
    ],
}

CASES = [
    ("agri", "들찬 복합비료 21-17-17 3포", [("F1", 3, "포")]),
    ("office", "볼펜 1,000EA", [("B1", 1000, "EA")]),
    ("office", "12,500개", [(None, 12500, "개")]),
    ("office", "볼펜 1,000EA, 생수 20병", [("B1", 1000, "EA"), ("W1", 20, "병")]),
    ("office", "볼펜 10,생수 20병", [("B1", 10, "EA"), ("W1", 20, "병")]),
    # 규격 숫자(#294)
    ("office", "생수 500ml 20병", [("W1", 20, "병")]),
    ("office", "생수 500 ML 20병", [("W1", 20, "병")]),
    ("office", "복사지 A4 80g 3박스", [("P1", 3, "박스")]),
    ("office", "복사지 a480g 3박스", [("P1", 3, "박스")]),
    ("office", "볼펜 0.5 10EA", [("B1", 10, "EA")]),
    ("agri", "들찬 복합비료 21-17-17 20kg 3포", [("F1", 3, "포")]),
    ("agri", "멀칭비닐 0.02 x 120 5롤", [("M1", 5, "롤")]),
    # 수량 꼴 규격(맨 숫자·숫자+단위)은 뒤에 수량이 또 있을 때만 규격이다
    ("office", "클립 100 5통", [("C1", 5, "통")]),
    ("office", "클립 100통", [("C1", 100, "통")]),
    ("office", "클립 100통 12월 20일까지", [("C1", 100, "통")]),
    ("office", "종이컵 1000개 2박스", [("G1", 2, "박스")]),
    # 다른 품목의 줄은 규격과 같은 숫자여도 수량이다
    ("office", "클립 2통, 생수 100병", [("C1", 2, "통"), ("W1", 100, "병")]),
]


@pytest.mark.parametrize(("who", "text", "expected"), CASES, ids=[c[1] for c in CASES])
def test_order_numbers(who: str, text: str, expected: list[tuple[str | None, int, str]]) -> None:
    ref = P.reference_from_dict({"products": PRICE_LISTS[who]})
    assert [(line.code, line.qty, line.unit) for line in P.build_lines(ref, text)] == expected


# 목록에 없는 단위(#307)는 적힌 그대로 남겨 환산 확인
UNKNOWN_UNITS = [
    ("agri", "들찬 복합비료 21-17-17 2톤", 2, "톤"),
    ("agri", "들찬 복합비료 21-17-17 40kg", 40, "kg"),
    ("office", "볼펜 2다스", 2, "다스"),
    ("office", "볼펜 2꾸러미", 2, "꾸러미"),
    ("office", "볼펜 2bdl 부탁", 2, "bdl"),
    ("office", "볼펜 2송이", 2, "송이"),
    ("office", "볼펜 5키로만", 5, "키로"),
    ("office", "볼펜 2톤씩 보내주세요", 2, "톤"),
]


@pytest.mark.parametrize(
    ("who", "text", "qty", "unit"), UNKNOWN_UNITS, ids=[c[1] for c in UNKNOWN_UNITS]
)
def test_unknown_unit_is_kept(who: str, text: str, qty: int, unit: str) -> None:
    ref = P.reference_from_dict({"products": PRICE_LISTS[who]})
    (line,) = P.build_lines(ref, text)
    assert (line.qty, line.unit) == (qty, unit)
    listed = {"agri": "포", "office": "EA"}[who]
    assert line.unit_flag == f"단가표 단위는 {listed} — 환산 확인"


# 숫자에 붙은 조사·부탁·때·돈 말은 단위가 아니다
UNITLESS = [
    "볼펜 2",
    "볼펜 2요",
    "볼펜 2만 더",
    "볼펜 2으로",
    "볼펜 2입니다",
    "볼펜 2부탁드려요",
    "볼펜 2주세요",
    "볼펜 2정도",
]


@pytest.mark.parametrize("text", UNITLESS)
def test_number_without_unit_takes_price_list_unit(text: str) -> None:
    ref = P.reference_from_dict({"products": PRICE_LISTS["office"]})
    (line,) = P.build_lines(ref, text)
    assert (line.qty, line.unit) == (2, "EA")
    assert line.unit_flag == "단위 없음 — 단가표 단위(EA)로 채움"


@pytest.mark.parametrize("word", ["2시", "3번", "5만원", "101호", "2층", "10월분", "90x120"])
def test_time_money_and_place_words_are_not_units(word: str) -> None:
    assert {q.unit for q in P.find_qtys(word)} <= {None}
