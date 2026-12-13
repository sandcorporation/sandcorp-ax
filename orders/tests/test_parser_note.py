"""품목 없는 글 줄의 부탁은 비고 초깃값이 된다(#365)."""

import json
from collections.abc import Callable
from pathlib import Path

import pytest

from orders import parser as P

REF = P.reference_from_dict(
    json.loads((Path(__file__).parent / "data" / "reference.json").read_text())
)
OFFICE = P.reference_from_dict(
    {
        "products": [{"code": "P1", "name": "복사지", "unit": "박스"}],
        "customers": [
            {"code": "C1", "name": "가나상회", "contact": "김하나", "phone": "010-0000-0000"}
        ],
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
        # 한 줄에 이어 쓴 부탁도 다른 칸에 못 들어가면 비고에 남는다(#335)
        (OFFICE, "복사지 3박스 조심히 내려 주세요", "조심히 내려 주세요"),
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


# 인사·맺음말·서명만 있는 줄 44개
SMALL_TALK = (  # noqa: SIM905
    "주문 부탁드립니다|확인 부탁드립니다|배송 부탁드립니다|발주합니다|주문이요|주문할게요|"
    "발주 부탁드려요|주문드립니다|아래와 같이 주문합니다|잘 부탁드립니다|항상 감사합니다|"
    "늘 감사합니다|감사드립니다|고맙습니다~|수고 많으십니다|수고하세요|수고 많으셨습니다|"
    "고생하세요|고생 많으십니다|좋은 하루 되십시오|좋은 하루 되세요|즐거운 주말|"
    "좋은 주말 보내세요|안녕하세요^^|안녕하십니까|안녕히 계세요|네 알겠습니다|"
    "가나상회 김하나 과장입니다|김하나 드림|담당자님 안녕하세요|사장님 늘 감사합니다|이상입니다|"
    "이모티콘|삭제된 메시지입니다.|동영상|사진 3장|Mobile 010-0000-0000|Tel. 010-0000-0000|"
    "010-0000-0000|E-mail: hana@example.com|hana@example.com|www.example.com|"
    "홈페이지 https://example.com|T. 010-0000-0000 / H.P 01000000000"
).split("|")

ASKED = [
    "010-0000-0000으로 전화 주세요",
    "받는 사람 홍길동 010-0000-0000",
    "빨리 부탁드려요",
    "연락 부탁드립니다",
    "전화 부탁드려요",
    "오늘 배송 부탁드려요",
    "이사 갑니다",
    "늘 오던 뒷문으로 오세요",
    # 번호가 인사·직함 말과 함께 있으면 서명이 아니다(#370)
    "배송 연락처 010-1234-5678",
    "배송 연락처: 010-1234-5678",
    "담당자 연락처 010-1234-5678",
    "소장님 010-1234-5678",
    "사장님 전화 010-1234-5678",
    "받는 분 010-1234-5678",
    "도착 전 연락 010-1234-5678",
    # 거래처 이름과 보낼 곳 말
    "가나상회 배송 부탁드립니다",
    "가나상회 보내주세요",
    # 거래처 장부에 없는 번호는 받는 사람 것일 수 있다(#374)
    "010-1234-5678",
    "Tel. 02-000-0000",
    "연락처 010-1234-5678",
    "T. 010-0000-0000 / F. 02-000-0001",
]


def test_small_talk_lines_stay_out_of_the_note() -> None:
    assert len(SMALL_TALK) == 44
    notes = {
        line: P.parse(OFFICE, f"가나상회 복사지 3박스\n{line}", today="2026-04-20").note
        for line in SMALL_TALK
    }
    assert {line: note for line, note in notes.items() if note} == {}


@pytest.mark.parametrize("line", ASKED)
def test_a_line_that_says_something_stays_in_the_note(line: str) -> None:
    assert line in P.parse(OFFICE, f"가나상회 복사지 3박스\n{line}", today="2026-04-20").note


@pytest.mark.parametrize("lead", ["도착하면 아래 번호로 전화 주세요", "받는 분 연락처"])
def test_a_number_on_its_own_line_stays_with_the_line_that_points_to_it(lead: str) -> None:
    draft = P.parse(REF, f"석회고토 3포\n{lead}\n010-1234-5678", today="2026-04-20")
    assert draft.note == f"{lead} / 010-1234-5678"


def test_a_building_number_makes_no_line() -> None:
    line = "101동 1203호 문 앞에 놔 주세요"
    draft = P.parse(REF, f"석회고토 3포\n{line}", today="2026-04-20")
    assert len(draft.lines) == 1
    assert line in draft.note


DROPPED = [
    (REF, "석회고토 3포", "공동현관 비밀번호 1234 누르고 들어오세요"),
    (REF, "석회고토 3포", "석회고토는 비 안 맞게 창고 안쪽에 넣어 주세요"),
    (REF, "석회고토 3포", "경비실에 1포만 두고 나머지는 하우스 안에 넣어 주세요"),
    (REF, "석회고토 3포", "5톤 차는 못 들어와요"),
    (REF, "석회고토 3포", "개 2마리 있으니 조심하세요"),
    (OFFICE, "복사지 3박스", "세금계산서 2부 같이 넣어 주세요"),
    (OFFICE, "복사지 3박스", "복사지는 3층 총무팀, 전화 먼저 주세요"),
]


# 품목·수량이 읽히는 줄 — 쉼표 없이 붙은 부탁·연락처도 있다(#370·#374)
DROPPED += [
    (REF, "석회고토 3포", "원예용 상토 5포"),
    (REF, "석회고토 3포", "들찬 복합비료 21-17-17 2포"),
    (REF, "석회고토 3포", "석회고토 7포"),
    (REF, "석회고토 3포", "멀칭비닐 2롤"),
    (OFFICE, "복사지 3박스", "복사지 4박스"),
    (REF, "석회고토 3포", "석회고토 1포는 경비실에 맡겨 주세요"),
    (REF, "석회고토 3포", "비닐 1장 덮어 주세요"),
    (REF, "석회고토 3포", "석회고토는 2포씩 묶어서 창고 안에 넣어 주세요"),
    (REF, "석회고토 3포", "석회고토 2포는 010-1234-5678 박사장님께 주세요"),
    (REF, "석회고토 3포", "원예용 상토 5포 받는 분 010-1234-5678"),
    (REF, "석회고토 3포", "원예용 상토 2포, 문 앞에 놔 주세요"),
    (OFFICE, "복사지 3박스", "복사지 2박스 있던 자리에 놔 주세요"),
]


def _drop(ref: P.Reference, text: str, gone: Callable[[P.Line], bool]) -> str:
    """`gone` 인 품목 줄을 빼고 난 비고."""
    draft = P.parse(ref, text, today="2026-04-20")
    dropped = [x for x in draft.lines if gone(x)]
    assert dropped
    draft.lines = [x for x in draft.lines if not gone(x)]
    P.keep_dropped(draft, dropped)
    return draft.note


@pytest.mark.parametrize(("ref", "first", "line"), DROPPED)
def test_a_dropped_line_moves_to_the_note_whole(ref: P.Reference, first: str, line: str) -> None:
    note = _drop(ref, f"{first}\n{line}", lambda x: x.line_text == line)
    assert note.endswith(f"뺀 줄: {line}")


def test_a_dropped_piece_of_a_kept_line_is_named_alone() -> None:
    note = _drop(REF, "석회고토 2포, 복합비료 1포", lambda x: x.raw == "복합비료 1포")
    assert note.endswith("뺀 줄: 복합비료 1포")


def _drop_item(text: str, item: str) -> str:
    """품목 낱말이 `item` 인 줄을 빼고 난 비고(#423). 기준 자료를 넘겨 조각을 잘라 낸다."""
    draft = P.parse(REF, text, today="2026-04-20")
    dropped = [x for x in draft.lines if x.item.endswith(item)]
    assert len(dropped) == 1
    draft.lines = [x for x in draft.lines if x is not dropped[0]]
    P.keep_dropped(draft, dropped, REF)
    return draft.note.split("뺀 줄: ", 1)[1]


@pytest.mark.parametrize(
    ("text", "item", "moved"),
    [
        ("편옥자 원예용 상토 10포 지우개", "지우개", "지우개"),
        ("편옥자님 원예용 상토 10포 지우개", "지우개", "지우개"),
        ("상토 10포 지우개 2개는 경비실에", "지우개", "지우개 2개는 경비실에"),
        ("석회고토 2포 복합비료 1포", "복합비료", "복합비료 1포"),
        ("석회고토 2포 복합비료 1포", "석회고토", "석회고토 2포"),
        # 남는 품목의 글을 확실히 잘라 낼 수 없으면 줄 전체를 남긴다
        ("상토 10포 지우개", "상토", "상토 10포 지우개"),
        ("석회고토 3포 비닐 덮어 주세요", "석회고토", "석회고토 3포 비닐 덮어 주세요"),
        ("경비실에 두고 상토 10포 지우개", "지우개", "경비실에 두고 상토 10포 지우개"),
        # 수량이 같아도 이름과 자리로 가린다
        ("상토 10포 석회고토 10포", "석회고토", "석회고토 10포"),
        ("상토 10포 석회고토 10포", "상토", "상토 10포"),
        ("석회고토 1포 복합비료 1포 상토 1포", "복합비료", "복합비료 1포"),
        ("편옥자 상토 10포 석회고토 10포 지우개", "지우개", "지우개"),
        # 남는 품목의 수량에 조사·말이 붙어 있으면 누구 것인지 몰라 줄 전체
        (
            "상토 10포는 편옥자네 석회고토 3포는 김영수네",
            "석회고토",
            "상토 10포는 편옥자네 석회고토 3포는 김영수네",
        ),
        ("석회고토 3포 상토 10포씩", "석회고토", "석회고토 3포 상토 10포씩"),
    ],
)
def test_a_dropped_item_of_a_shared_piece_is_named_without_the_kept_one(
    text: str, item: str, moved: str
) -> None:
    assert _drop_item(text, item) == moved


def test_dropping_every_item_of_a_text_line_names_the_whole_line() -> None:
    draft = P.parse(REF, "석회고토 3포\n상토 10포 지우개", today="2026-04-20")
    gone, draft.lines = draft.lines[1:], draft.lines[:1]
    P.keep_dropped(draft, gone, REF)
    assert draft.note == "뺀 줄: 상토 10포 지우개"
