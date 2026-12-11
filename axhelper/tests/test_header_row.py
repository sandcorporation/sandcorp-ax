"""머리 줄 자동 고르기: 위 10줄 중 글자 칸이 가장 많은 첫 줄. DB 없이."""

from datetime import datetime
from typing import Any

import pytest

from axhelper.excel import FakeExcel, pick_header_row

HEAD: dict[str, Any] = {"A": "id", "B": "거래처", "C": "마을", "D": "전화"}
LINE: dict[str, Any] = {"A": "C001", "B": "박말순", "C": "솔내읍", "D": "010-0000-0000"}


@pytest.mark.parametrize(
    ("lines", "expected"),
    [
        pytest.param({1: HEAD, 2: LINE}, 1, id="첫 줄이 머리, 아래 자료와 칸 수가 같으면 위"),
        pytest.param({3: HEAD, 4: LINE}, 3, id="빈 줄"),
        pytest.param({1: {"A": "거래처 장부"}, 3: HEAD, 4: LINE}, 3, id="제목 줄"),
        pytest.param(
            {1: {"A": "작성", "B": "경리"}, 2: {"A": "※ 매일 저장"}, 4: HEAD, 5: LINE},
            4,
            id="표 위 메모",
        ),
        pytest.param(
            {
                1: {"A": 1, "B": 2.0, "C": 3, "D": datetime(2026, 4, 14), "E": "12,000"},
                2: HEAD,
            },
            2,
            id="숫자·날짜 칸은 글자 칸이 아니다",
        ),
        pytest.param({2: HEAD, 11: {**LINE, "E": "비고"}}, 2, id="10줄 아래는 안 본다"),
        pytest.param({}, 1, id="빈 탭"),
        pytest.param(
            {1: {"A": "id", "B": "거래처", "D": "전화"}, 2: LINE},
            1,
            id="빈칸 머리",
        ),
    ],
)
def test_pick_header_row(lines: dict[int, dict[str, Any]], expected: int) -> None:
    assert pick_header_row(FakeExcel({"탭": lines}), "탭") == expected


def test_header_keeps_column_positions_and_drops_trailing_blanks() -> None:
    excel = FakeExcel({"탭": {1: {"B": " 거래처 ", "D": 2026.0, "F": None, "G": ""}}})
    assert excel.header("탭", 1) == ["", "거래처", "", "2026"]
    assert excel.header("탭", 9) == []
