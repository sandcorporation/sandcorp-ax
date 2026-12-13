"""모르는 품목은 품목 빈 줄로 막힌다(#335). DB·네트워크 없음."""

from __future__ import annotations

import pytest

from orders import parser as P
from orders.tests.test_parser_quantity import PRICE_LISTS, VAGUE

Expected = list[tuple[object, ...]]

SEED = [
    {"code": "S9", "name": "청송이 고추종자", "unit": "봉", "aliases": ["고추종자"]},
    {"code": "F1", "name": "들찬 복합비료 21-17-17", "unit": "포"},
    {"code": "G1", "name": "석회고토", "unit": "포", "aliases": ["고토"]},
]


def _lines(who: str, text: str) -> tuple[P.Reference, list[P.Line]]:
    products = SEED if who == "seed" else PRICE_LISTS[who]
    ref = P.reference_from_dict({"products": products, "vague": VAGUE})
    return ref, P.build_lines(ref, text)


def _blocked(ref: P.Reference, lines: list[P.Line]) -> bool:
    return any(
        not line.code or line.qty is None or P.unit_issue(ref, line, line.code) for line in lines
    )


# (단가표, 글, 줄들 (품목 코드, 품목 빈 줄이면 품목 글, 수량)) — 모두 확인이 막힌다
UNKNOWN = [
    ("agri", "퇴비 20포 고토 3포", [("퇴비", 20), ("G1", 3)]),
    ("office", "딱풀 5박스 복사지 3박스", [("딱풀", 5), ("P1", 3)]),
    ("agri", "고토 5포 종자 두 판", [("G1", 5), ("종자", 2)]),
    ("office", "볼펜 10EA 딱풀 열 자루", [("B1", 10), ("딱풀", 10)]),
    ("office", "볼펜 10EA 지우개", [("B1", 10), ("지우개", None)]),
    ("agri", "10말뚝 5", [("", 10), ("K1", 5)]),
    ("agri", "고토 5포 장갑 좀 넣어 주세요", [("G1", 5), ("장갑", None)]),
    ("agri", "고토 5포, 부직포, 상토 10포", [("G1", 5), ("부직포", None), ("S1", 10)]),
    ("agri", "고토 5포 호미 3자루, 낫 두 자루", [("G1", 5), ("호미", 3), ("낫", 2)]),
    ("office", "1 볼펜 10EA", [("", 1), ("B1", 10)]),
    # #335 댓글
    ("agri", "원예용 상토 15포 유박 2.5", [("S1", 15), ("유박", None)]),
    ("agri", "원예용 상토 15포 비료 2.5", [("S1", 15), ("N1", None)]),
    ("seed", "말끔탄 수화제 4봉 청송이 고추종자 3봉", [("말끔탄 수화제", 4), ("S9", 3)]),
    ("seed", "복합비료 2포랑 석회고토 5포", [("복합비료", 2), ("G1", 5)]),
    ("agri", "10포랑 고토", [("", 10), ("G1", None)]),
    ("office", "볼펜 10EA 파란 지우개", [("B1", 10), ("지우개", None)]),
    ("office", "복사지 3박스 딱풀 두 다스", [("P1", 3), ("딱풀", 2)]),
    ("office", "3박스 딱풀", [("딱풀", 3)]),
    ("agri", "상토 15포 석회고토", [("S1", 15), ("G1", None)]),  # 한 품목은 한 줄
    ("agri", "상토 6포, 전정가위", [("S1", 6), ("전정가위", None)]),
    ("office", "볼펜 10EA 지우개 내일까지", [("B1", 10), ("지우개", None)]),  # 때 말에 안 묻힌다
    ("office", "볼펜 10EA 지우개 내일 보내주세요", [("B1", 10), ("지우개", None)]),
    ("office", "볼펜 10EA 지우개 오늘 중으로", [("B1", 10), ("지우개", None)]),
]


@pytest.mark.parametrize(("who", "text", "expected"), UNKNOWN, ids=[c[1] for c in UNKNOWN])
def test_unknown_item_blocks_its_own_line(who: str, text: str, expected: Expected) -> None:
    ref, lines = _lines(who, text)
    assert [(line.code or line.item, line.qty) for line in lines] == expected
    assert _blocked(ref, lines)
    for line in lines:  # 근거 원문은 적은 글 그대로다
        assert line.raw and line.raw in text
        assert line.line_text == text


# (단가표, 글, 줄들 (품목 코드, 수량)) — 품목이 아닌 말은 줄을 만들지 않고 확인된다
KNOWN = [
    ("office", "볼펜 10EA 검정", [("B1", 10)]),
    ("agri", "상토 10포 아들이 받을 거예요", [("S1", 10)]),
    ("office", "복사지 3박스 총무팀", [("P1", 3)]),
    ("office", "복사지 3박스 탕비실", [("P1", 3)]),
    ("office", "복사지 3박스 세금계산서 발행", [("P1", 3)]),
    ("office", "복사지 3박스\n총무팀\n탕비실\n세금계산서 발행", [("P1", 3)]),
    ("agri", "고토 5포 창고 열쇠는 문 위에 있어요", [("G1", 5)]),
    ("agri", "고토 5포\n즐거운 주말 되세요\n입금은 25일에 할게요", [("G1", 5)]),
    ("office", "볼펜 10 호치키스 5", [("B1", 10), ("H1", 5)]),
    ("agri", "고토 5포 동네 회관 마당", [("G1", 5)]),
    ("agri", "고토 5포 아침 일찍요", [("G1", 5)]),
    ("agri", "고토 5포 받는 분 010-0000-5678", [("G1", 5)]),
    ("agri", "원예용 상토 42포 3층 회의실과 휴게실로 보내주세요", [("S1", 42)]),
    ("agri", "상토 10포 개당 4,350원", [("S1", 10)]),
    ("agri", "고토 5포 안동 김씨 올림", [("G1", 5)]),
    ("agri", "고토 5포도 같이요", [("G1", 5)]),
    ("agri", "고토 5포 추가요", [("G1", 5)]),
    ("agri", "상토 9포 비 오면 천막 덮어 주세요", [("S1", 9)]),
    ("office", "볼펜 10EA 주말에 봐요", [("B1", 10)]),
    ("agri", "고토 5포 새벽에 나가니 전화 주세요", [("G1", 5)]),
    ("agri", "고토 5포 12월 18일(금) 오전 중", [("G1", 5)]),
    ("agri", "고토 5포 내일 배송, 내일 오전이요", [("G1", 5)]),
    ("agri", "1. 상토 3포\n2. 내일 오전에 오세요", [("S1", 3)]),
]


@pytest.mark.parametrize(("who", "text", "expected"), KNOWN, ids=[c[1] for c in KNOWN])
def test_non_item_words_do_not_make_lines(who: str, text: str, expected: Expected) -> None:
    ref, lines = _lines(who, text)
    assert [(line.code, line.qty) for line in lines] == expected
    assert not _blocked(ref, lines)


@pytest.mark.parametrize(
    ("who", "text", "expected"),
    [
        ("agri", "301ㆍ302호 상토 10포", [("S1", 10)]),  # 곳이 둘이면 수량은 두고 묻는다(#357)
        ("agri", "301-302호 상토 10포", [("S1", 10)]),
        ("agri", "302호 상토 10포", [("S1", 10)]),
        ("agri", "상토 10 302호", [("S1", 10)]),
        ("office", "302호 지우개 10자루", [("302호 지우개", 10)]),
        ("office", "지우개 10 302호", [("지우개", 10)]),
        ("office", "볼펜 10 호치키스 5", [("B1", 10), ("H1", 5)]),
    ],
)
def test_place_number_is_not_a_quantity(who: str, text: str, expected: Expected) -> None:
    _, lines = _lines(who, text)
    assert [(line.code or line.item, line.qty) for line in lines] == expected


def test_numbered_line_without_quantity_is_still_an_item_line() -> None:
    ref, lines = _lines("agri", "1. 상토 3포\n2. 모종삽")
    assert [(line.code or line.item, line.qty) for line in lines] == [("S1", 3), ("모종삽", None)]
    assert _blocked(ref, lines)
    assert [line.line_text for line in lines] == ["1. 상토 3포", "2. 모종삽"]


# 전화번호 뒤 조사와 시각 꼬리는 품목 빈 줄이 되지 않는다(#335 리뷰)
NOT_A_NEW_LINE = [
    "010-1234-5678로 전화주세요",
    "010-1234-5678로 연락주세요",
    "010-1234-5678 로 전화 주세요",
    "010-0000-1001로 전화주세요",
    ". 010-1234-5678로 전화주세요",
    "7시 이후",
    "내일 두시",
    "오후 세시쯤",
    "열시까지",
    "두시 이후로 부탁드려요",
    "점심 이후",
    "내일 이후로",
    "다음주 이후",
    "20일 이후로 주세요",
    "20일 이후 아무때나",
    "20일 전까지",
    "18~20일 사이",
    "오후 2시에서 4시 사이",
    "2~4시 사이",
    "2시~4시",
    "오전 9시~12시 사이에 와주세요",
    "5시 넘어서",
    "3시 넘어서 와주세요",
    "일요일 빼고",
    "일요일 제외",
    "일요일 빼고 아무때나요",
]


@pytest.mark.parametrize("words", NOT_A_NEW_LINE)
def test_a_phone_or_time_tail_is_not_an_item(words: str) -> None:
    ref, lines = _lines("agri", f"상토 10포 {words}")
    assert [(line.code, line.qty) for line in lines] == [("S1", 10)]
    assert not _blocked(ref, lines)


# 거래처 이름이나 센 수가 섞여도, 그것을 뺀 나머지가 품목이면 줄을 만든다(#335 리뷰)
NAMED = P.reference_from_dict(
    {
        "products": PRICE_LISTS["agri"],
        "vague": VAGUE,
        "customers": [{"code": "C001", "name": "박말순"}, {"code": "C006", "name": "편옥자"}],
    }
)


@pytest.mark.parametrize(
    ("text", "unknown"),
    [
        ("박말순 상토 10포 호미 둘", ["호미"]),
        ("박말순 상토 10포 호미 셋", ["호미"]),
        ("박말순 상토 10포 장갑 다섯", ["장갑"]),
        ("박말순 상토 10포 호미 하나 낫 둘", ["호미 낫"]),
        ("박말순 상토 10포 테이프 몇 개", ["테이프"]),
        ("박말순 상토 10포 가위 하나 풀 둘", ["가위 풀"]),
        ("박말순 장갑, 상토 10포", ["장갑"]),
        ("박말순 장갑 그리고 상토 10포", ["장갑"]),
        ("박말순 장갑이랑 상토 10포", ["장갑"]),
        ("박말순 장갑하고 상토 10포", ["장갑"]),
        ("박말순 장갑과 상토 10포", ["장갑"]),
        ("박말순 장갑 좀 하고요 상토 10포 주세요", ["장갑"]),
        ("박말순 장갑도 주시고 상토 10포", ["장갑"]),
        ("박말순 장갑/상토 10포", ["장갑"]),
        ("박말순 장갑+상토 10포", ["장갑"]),
        ("박말순 장갑 하나랑 상토 10포", ["장갑"]),
        ("박말순 호미 둘 상토 10포", ["호미"]),
        ("박말순 호미랑 낫이랑 상토 10포", ["호미 낫"]),
    ],
)
def test_an_unknown_item_beside_a_name_or_a_count_is_blocked(text: str, unknown: list[str]) -> None:
    lines = P.build_lines(NAMED, text)
    assert [line.item for line in lines if not line.code] == unknown
    assert [(line.code, line.qty) for line in lines if line.code] == [("S1", 10)]


@pytest.mark.parametrize(
    "text",
    [
        "박말순 상토 10포 하나 더",
        "박말순 상토 10포 아들 박말순이 받을 거예요",
        "박말순 상토 10포 편옥자한테 전해주세요",
        "박말순 상토 10포 편옥자씨 창고에",
        "박말순이에요 상토 10포요",
        "박말순 상토 10포 나눠서 주세요",
        "박말순 상토 10포 몇 시에 오세요",
        "박말순 상토 10포 두 군데로",
        "박말순 양파랑 마늘 밭에 쓸 상토 10포",
        "박말순 편옥자랑 나눌 상토 10포",
        "박말순 사과 상토 10포",
    ],
)
def test_names_counts_and_remarks_alone_make_no_line(text: str) -> None:
    lines = P.build_lines(NAMED, text)
    assert [(line.code, line.qty) for line in lines] == [("S1", 10)]
