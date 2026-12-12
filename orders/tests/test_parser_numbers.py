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
