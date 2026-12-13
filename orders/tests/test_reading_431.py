"""새로 막히는 주문 줄과 말없이 지나가는 읽기(#431). 예문의 이름은 가상이다."""

from __future__ import annotations

import pytest

from orders.tests.test_reading_428 import _blocked, _draft, _items, _maybe

# ── 1. 달라는 말의 꼴이 아닌 홀로 선 줄은 막지 않는다 ────────────────────────────────────
NOT_BLOCKING = [
    # 이슈의 예문
    "이대로 주세요",
    "그래도 빨리 보내주세요",
    "밭에도 갖다 주세요",
    "거기라도 갖다 주세요",
    "계좌번호 알려주세요",
    "지게차 불러주세요",
    "- 배송지: 푸른빌라",
    # 「…대로」「…에(도)」「…라도」「…래도」 — 물건이 아니라 방법·곳
    "그대로 주세요",
    "말한대로 보내주세요",
    "하던대로 갖다 주세요",
    "적힌대로 보내주세요",
    "논에도 내려 주세요",
    "밭에 갖다 주세요",
    "집에라도 놓아 주세요",
    "뒤에라도 넣어 주세요",
    "언제라도 보내주세요",
    "안 그래도 빨리 부탁해요 주세요",
    # 「…알려·연락·확인해·적어·해 주세요」 — 물건을 달라는 말이 아니다
    "도착시간 알려주세요",
    "입금계좌 알려 주세요",
    "기사번호 적어 주세요",
    "영수증 끊어 주세요",
    "미리 연락 주세요",
    "가격 확인해 주세요",
    "- 계좌번호 알려주세요",
    "포장 꼼꼼히 해 주세요",
    "빨리 처리 해 주세요",
    # 앞말에 붙여 쓴 「…주세요」
    "문 열어주세요",
    "차 세워주세요",
    "한번 살펴주세요",
    "길가에 내려주세요",
    # 「- 이름표: 값」
    "- 배송장소: 푸른빌라",
    "- 배달지: 큰나무 옆",
    "- 도착지: 푸른빌라 뒤편",
    "- 주소: 푸른빌라",
    "- 결제: 계좌이체",
    "- 입금자: 홍길동",
    "- 연락처: 010-1234-5678",
    "- 받는분: 홍길동",
    "- 비고: 문 앞",
    "- 상호: 푸른상사",
    "- 업체명: 푸른빌라",
    "- 요청사항: 조용히",
]


@pytest.mark.parametrize("row", NOT_BLOCKING)
def test_a_lone_row_that_does_not_ask_for_a_thing_does_not_block(row: str) -> None:
    for text in (f"상토 10포\n{row}", f"{row}\n상토 10포"):
        draft = _draft(text)
        assert not _items(draft)
        assert not _blocked(draft)


@pytest.mark.parametrize(
    ("row", "name"),
    [
        ("장갑도 주세요", "장갑"),
        ("양동이 주세요", "양동이"),
        ("- 호미", "호미"),
        ("장갑 주세요", "장갑"),
        ("장갑주세요", "장갑"),
        ("장갑을 갖다 주세요", "장갑"),
        ("장갑 보내주세요", "장갑"),
        ("장갑도 갖다 주세요", "장갑"),
        ("지우개도 넣어 주세요", "지우개"),
        ("모래도 주세요", "모래"),
        ("모종삽 빨리 보내주세요", "모종삽"),
        ("- 품목: 장갑", "장갑"),
        ("- 모종삽 챙겨 주세요", "모종삽"),
    ],
)
def test_a_lone_row_that_clearly_asks_for_an_unknown_thing_still_blocks(
    row: str, name: str
) -> None:
    draft = _draft(f"상토 10포\n{row}")
    assert [n for n in _items(draft) if name in n]


# 꼴로 가를 수 없는 것은 막지 않고 알린다
@pytest.mark.parametrize(
    ("row", "name"),
    [
        ("계좌번호 알려주세요", "계좌번호"),
        ("지게차 불러주세요", "지게차"),
        ("장갑 적어 주세요", "장갑"),
        ("호미 해 주세요", "호미"),
    ],
)
def test_an_unclear_lone_row_is_told(row: str, name: str) -> None:
    draft = _draft(f"상토 10포\n{row}")
    assert not _blocked(draft)
    assert [n for n in _maybe(draft) if name in n]


# 이름표 줄은 막지 않는다 — 값이 날짜뿐이면 이름표가 품목일 수 있어 알린다(이슈 2).
# 「납기」는 「장갑」과 꼴이 같아 함께 알린다
@pytest.mark.parametrize(
    "row", ["- 장갑: 내일", "장갑: 내일", "* 호미: 모레", "납기: 내일", "* 납기: 내일"]
)
def test_a_labelled_thing_with_only_a_date_is_told(row: str) -> None:
    draft = _draft(f"상토 10포\n{row}")
    assert not _blocked(draft)
    assert _maybe(draft)


@pytest.mark.parametrize(
    "row", ["- 배송일: 내일", "- 희망일: 내일", "- 받는날: 모레", "- 수령일: 12/15"]
)
def test_a_date_label_is_quiet(row: str) -> None:
    draft = _draft(f"상토 10포\n{row}")
    assert not _blocked(draft)
    assert not _maybe(draft)


# 반대 문장 — 조사를 바꾸거나 붙여 써도 같은 기준으로 가른다
@pytest.mark.parametrize(
    "row",
    [
        "이대로만 보내주세요",
        "밭으로 갖다주세요",
        "창고에 넣어주세요",
        "집앞에라도 내려주세요",
        "그래도 빨리보내주세요",
        "계좌번호알려주세요",
        "지게차 좀 불러주세요",
        "-배송지: 푸른빌라",
    ],
)
def test_the_opposite_sentences_of_common_rows_do_not_block(row: str) -> None:
    draft = _draft(f"상토 10포\n{row}")
    assert not _items(draft)
    assert not _blocked(draft)


@pytest.mark.parametrize(
    ("row", "name"),
    [
        ("장갑만 주세요", "장갑"),
        ("장갑좀 주세요", "장갑"),
        ("호미도주세요", "호미"),
        ("장갑 갖다주세요", "장갑"),
        ("전지 가위 주세요", "가위"),
        ("왕겨 주세요", "왕겨"),
    ],
)
def test_the_opposite_sentences_of_asked_things_block(row: str, name: str) -> None:
    draft = _draft(f"상토 10포\n{row}")
    assert [n for n in _items(draft) if name in n]
