"""줄 앞·품목 앞의 목록 번호는 수량이 아니다(#346). DB·네트워크 없음."""

from __future__ import annotations

import re

import pytest

from orders import parser as P
from orders.tests.test_parser_quantity import PRICE_LISTS, VAGUE

# (단가표, 글, 줄들 (품목 코드, 수량))
NUMBERED = [
    ("office", "1) 볼펜 10EA", [("B1", 10)]),
    ("office", "1. 볼펜 10EA", [("B1", 10)]),
    ("agri", "1) 상토 10포 2) 고토 5포", [("S1", 10), ("G1", 5)]),
    ("agri", "1. 상토 10포\n2. 고토 5포", [("S1", 10), ("G1", 5)]),
    ("agri", "① 상토 10포 ② 고토 5포", [("S1", 10), ("G1", 5)]),
    ("office", "① 볼펜 10EA ② 호치키스 5개", [("B1", 10), ("H1", 5)]),
    ("agri", "1️⃣ 상토 10포\n2️⃣ 고토 5포", [("S1", 10), ("G1", 5)]),
    ("agri", "⑴ 상토 10포 ⒉ 고토 5포", [("S1", 10), ("G1", 5)]),
    ("agri", "- 1) 상토 10포\n- 2) 고토 5포", [("S1", 10), ("G1", 5)]),
    ("agri", "1) 상토\n2) 고토", [("S1", None), ("G1", None)]),
    ("agri", "상토 10. 고토 5포", [("S1", 10), ("G1", 5)]),
    ("agri", "상토 1.5포", [("S1", 1.5)]),
    ("agri", "1.5포 상토", [("S1", 1.5)]),
]


@pytest.mark.parametrize(("who", "text", "expected"), NUMBERED, ids=[c[1] for c in NUMBERED])
def test_list_number_is_not_a_quantity(
    who: str, text: str, expected: list[tuple[object, ...]]
) -> None:
    ref = P.reference_from_dict({"products": PRICE_LISTS[who], "vague": VAGUE})
    lines = P.build_lines(ref, text)
    assert [(line.code, line.qty) for line in lines] == expected
    for line in lines:
        assert not re.match(r"[12][.)](?!\d)|[①②⑴⒉]", line.raw)
        assert line.item in ("상토", "고토", "볼펜", "호치키스")


@pytest.mark.parametrize("text", ["네 말씀하신 대로", "한 번 확인해 주세요", "① ② ③"])
def test_words_that_only_look_counted_are_not_quantities(text: str) -> None:
    ref = P.reference_from_dict({"products": PRICE_LISTS["agri"]})
    assert P.find_qtys(text, ref) == []
