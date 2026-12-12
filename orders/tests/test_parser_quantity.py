"""무엇이 수량이고 무엇이 단위인가(#313·#314·#315) — 두 단가표 예. DB·네트워크 없음."""

from __future__ import annotations

import pytest

from orders import parser as P

PRICE_LISTS = {
    "agri": [
        {"code": "S1", "name": "상토", "spec": "50L", "unit": "포"},
        {"code": "N1", "name": "비료", "spec": "20kg", "unit": "포"},
        {"code": "F1", "name": "들찬 복합비료 21-17-17", "spec": "20kg", "unit": "포"},
    ],
    "office": [
        {"code": "P1", "name": "복사지", "spec": "80g", "unit": "박스"},
        {"code": "W1", "name": "생수", "spec": "500ml", "unit": "병"},
        {"code": "B1", "name": "볼펜", "spec": "", "unit": "EA"},
    ],
}

CASES = [
    # 소수는 한 수(#313)
    ("agri", "상토 0.5포", [("S1", 0.5, "포")]),
    ("agri", "상토 1.5포", [("S1", 1.5, "포")]),
    ("office", "복사지 0.5박스", [("P1", 0.5, "박스")]),
    # 단위 없는 소수·길이 치수는 규격이다
    ("office", "볼펜 0.7 10EA", [("B1", 10, "EA")]),
    ("office", "볼펜 0.5mm 10EA", [("B1", 10, "EA")]),
    ("agri", "상토 1.5", [("S1", None, None)]),
    # 숫자 뒤 부탁 말은 단위가 아니다(#314)
    ("agri", "상토 10해주세요", [("S1", 10, "포")]),
    ("agri", "상토 10줘", [("S1", 10, "포")]),
    ("agri", "상토 10드려요", [("S1", 10, "포")]),
    ("agri", "상토 10부탁해요", [("S1", 10, "포")]),
    ("agri", "상토 10해주세요 비료 5포", [("S1", 10, "포"), ("N1", 5, "포")]),
    # 적은 단위는 남긴다
    ("agri", "상토 2톤", [("S1", 2, "톤")]),
    ("agri", "상토 40kg", [("S1", 40, "kg")]),
    ("office", "볼펜 2다스", [("B1", 2, "다스")]),
    ("office", "볼펜 2다스만 보내주세요", [("B1", 2, "다스")]),
    ("office", "볼펜 2톤주세요", [("B1", 2, "톤")]),
    # 영문자에 붙은 숫자는 수량이 아니다(#315)
    ("office", "복사지 A4 보내주세요", [("P1", None, None)]),
    ("office", "복사지 A4 3박스", [("P1", 3, "박스")]),
    ("office", "복사지 B5 3박스", [("P1", 3, "박스")]),
    ("office", "볼펜x3", [("B1", 3, "EA")]),
    # 그대로여야 하는 것
    ("agri", "들찬 복합비료 21-17-17 3포", [("F1", 3, "포")]),
    ("office", "생수 500ml 20병", [("W1", 20, "병")]),
    ("office", "볼펜 1,000EA", [("B1", 1000, "EA")]),
]


@pytest.mark.parametrize(("who", "text", "expected"), CASES, ids=[c[1] for c in CASES])
def test_quantity_and_unit(who: str, text: str, expected: list[tuple[object, ...]]) -> None:
    ref = P.reference_from_dict({"products": PRICE_LISTS[who]})
    found = [
        (line.code, line.qty, line.unit if line.qty is not None else None)
        for line in P.build_lines(ref, text)
    ]
    assert found == expected


@pytest.mark.parametrize("text", ["A4", "B5 용지", "M10 볼트"])
def test_digit_after_latin_letter_is_not_a_quantity(text: str) -> None:
    assert P.find_qtys(text) == []


@pytest.mark.parametrize("ask", ["해주세요", " 주세요", "줘", " 부탁드려요"])
def test_request_words_do_not_name_the_next_item(ask: str) -> None:
    ref = P.reference_from_dict({"products": PRICE_LISTS["agri"]})
    assert [line.item for line in P.build_lines(ref, f"상토 10{ask} 비료 5포")] == ["상토", "비료"]
