"""주문 글의 숫자 가리기(#293·#294) — 두 단가표 예. DB·네트워크 없음."""

from __future__ import annotations

import pytest

from orders import parser as P

PRICE_LISTS = {
    "agri": [
        {"code": "F1", "name": "들찬 복합비료 21-17-17", "spec": "20kg", "unit": "포"},
    ],
    "office": [
        {"code": "P1", "name": "복사지", "spec": "A4 80g", "unit": "박스"},
        {"code": "W1", "name": "생수", "spec": "500ml", "unit": "병"},
        {"code": "B1", "name": "볼펜", "spec": "0.5", "unit": "EA"},
    ],
}

CASES = [
    ("agri", "들찬 복합비료 21-17-17 3포", [("F1", 3, "포")]),
    ("office", "볼펜 1,000EA", [("B1", 1000, "EA")]),
    ("office", "12,500개", [(None, 12500, "개")]),
    ("office", "볼펜 1,000EA, 생수 20병", [("B1", 1000, "EA"), ("W1", 20, "병")]),
    ("office", "볼펜 10,생수 20병", [("B1", 10, "EA"), ("W1", 20, "병")]),
]


@pytest.mark.parametrize(("who", "text", "expected"), CASES, ids=[c[1] for c in CASES])
def test_order_numbers(who: str, text: str, expected: list[tuple[str | None, int, str]]) -> None:
    ref = P.reference_from_dict({"products": PRICE_LISTS[who]})
    assert [(line.code, line.qty, line.unit) for line in P.build_lines(ref, text)] == expected
