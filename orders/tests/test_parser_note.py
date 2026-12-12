"""품목 없는 글 줄의 부탁은 비고 초깃값이 된다(#365)."""

import json
from pathlib import Path

import pytest

from orders import parser as P

REF = P.reference_from_dict(
    json.loads((Path(__file__).parent / "data" / "reference.json").read_text())
)
OFFICE = P.reference_from_dict(
    {
        "products": [{"code": "P1", "name": "복사지", "unit": "박스"}],
        "customers": [{"code": "C1", "name": "가나상회", "contact": "김하나"}],
    }
)
ASK = "비 오면 비닐 덮어 주세요. 전화 먼저 주세요"
SIGNED = "안녕하세요~\n복사지 3박스\n부탁드립니다!\n감사합니다 ^^\n가나상회 김하나 드림"
SECRET = "안녕하세요 비밀번호는 문에 적었어요"


@pytest.mark.parametrize(
    ("ref", "text", "note"),
    [
        (REF, f"편옥자님 석회고토 3포 부탁드려요\n{ASK}", ASK),
        (REF, f"석회고토 3포\n복합비료 2포\n{ASK}", ASK),
        (OFFICE, "복사지 3박스\n3층 총무팀에 맡겨 주세요", "3층 총무팀에 맡겨 주세요"),
        (OFFICE, "경비실에 말씀해 주세요\n복사지 3박스\n010-0000-0000으로 전화 주세요",
         "경비실에 말씀해 주세요 / 010-0000-0000으로 전화 주세요"),
        # 품목 줄의 때·곳 말은 전처럼 뽑고, 품목 없는 줄은 통째로 옮긴다
        (OFFICE, "복사지 3박스 내일까지\n창고로 부탁해요", "내일까지 / 창고로 부탁해요"),
        (OFFICE, f"{SECRET}\n복사지 3박스", SECRET),
        # 한 줄에 이어 쓴 부탁은 「받은 품목 글」에 남는다
        (OFFICE, "복사지 3박스 조심히 내려 주세요", ""),
        # 인사·서명만 있는 줄은 뺀다
        (OFFICE, SIGNED, ""),
        (OFFICE, "가나상회입니다\n복사지 3박스 보내주세요\n수고하세요", ""),
        (OFFICE, "사장님 좋은 하루 되세요\n복사지 3박스\n(사진)", ""),
    ],
)  # fmt: skip
def test_requests_on_lines_without_an_item_prefill_the_note(
    ref: P.Reference, text: str, note: str
) -> None:
    draft = P.parse(ref, text, today="2026-04-20")
    assert (draft.kind, draft.note) == ("order", note)
