"""한 줄에 한 손님(#336): 확실할 때만 건을 나누고, 아니면 「손님마다 빈 줄로」를 묻는다. DB 없음."""

from __future__ import annotations

import pytest

from orders import parser as P
from orders.tests.test_text_customer import THREE, ref

TODAY = "2026-12-12"  # 토
KIM, KIM2, PARK, PYEON = "C011", "C012", "C001", "C006"


def _parts(text: str) -> list[P.Draft]:
    return [P.parse(ref(), part, today=TODAY) for part in P.split_paste(text, ref())]


def _split_ask(draft: P.Draft) -> list[str]:
    return [w for a in draft.asks or () if a.kind == "split" for w in a.words]


def _kept(text: str) -> None:
    """나눈 결과에 원문의 어느 줄도 사라지지 않는다."""
    parts = P.split_paste(text, ref())
    for line in filter(str.strip, text.split("\n")):
        assert any(line in part.split("\n") for part in parts), line


ISSUE = "김영수 상토 10포\n박말순 어르신 가축분퇴비 20포\n편옥자 고토 5포"


def test_three_customers_one_line_each_make_three_cards() -> None:
    kim, park, pyeon = _parts(ISSUE)
    assert kim.customer.code is None and kim.customer.candidates == [KIM, KIM2]
    assert (park.customer.code, pyeon.customer.code) == (PARK, PYEON)
    assert [(x.code, x.qty) for x in park.lines] == [("F03", 20)]
    assert [(x.code, x.qty) for x in pyeon.lines] == [("F04", 5)]
    assert not any(_split_ask(d) for d in (kim, park, pyeon))
    _kept(ISSUE)


@pytest.mark.parametrize(
    "text",
    [
        "내일 배송\n박말순 고토 5포\n편옥자 상토 3포",
        "박말순 고토 5포\n편옥자 상토 3포\n내일 배송이요",
        "내일 보내주세요\n박말순 고토 5포\n편옥자 상토 3포\n감사합니다",
    ],
)
def test_a_day_on_the_first_or_last_line_goes_to_every_card(text: str) -> None:
    got = _parts(text)
    assert [d.customer.code for d in got] == [PARK, PYEON]
    assert [d.delivery_date for d in got] == ["2026-12-13"] * 2
    assert not any(d.date_flag for d in got)
    _kept(text)


def test_each_customer_keeps_its_own_day() -> None:
    park, pyeon = _parts("박말순 고토 5포 내일\n편옥자 상토 3포 모레")
    assert (park.delivery_date, pyeon.delivery_date) == ("2026-12-13", "2026-12-14")


def test_a_day_after_rows_that_have_their_own_is_not_guessed_whose() -> None:
    (only,) = _parts("박말순 고토 5포 내일\n편옥자 상토 3포\n모레 배송")
    assert _split_ask(only) == ["박말순", "편옥자"]


def test_the_same_customer_again_goes_to_one_card() -> None:
    text = "박말순 고토 5포\n편옥자 상토 3포\n박말순 복합비료 2포"
    park, pyeon = _parts(text)
    assert [d.customer.code for d in (park, pyeon)] == [PARK, PYEON]
    assert [x.qty for x in park.lines] == [5, 2]
    assert [x.qty for x in pyeon.lines] == [3]
    _kept(text)


@pytest.mark.parametrize(
    "text",
    [
        "1. 박말순 고토 5포\n2. 편옥자 상토 3포",
        "① 박말순 고토 5포\n② 편옥자 상토 3포",
        "1) 박말순 고토 5포\n2) 편옥자 상토 3포",
        "- 박말순 고토 5포\n- 편옥자 상토 3포",
        "박말순: 고토 5포\n편옥자: 상토 3포",
        "박말순 님 고토 5포\n편옥자 사장님 상토 3포",
        "박말순님 고토 5포\n편옥자씨 상토 3포",
        "박말순 어르신 고토 5포\n편옥자 어르신 상토 3포",
        "박말순네 고토 5포\n편옥자네 상토 3포",
        "박말순\n고토 5포\n편옥자\n상토 3포",
        "박말순\n고토 5포\n복합비료 2포\n편옥자\n상토 3포",
        "안녕하세요 주문입니다\n박말순 고토 5포\n편옥자 상토 3포",
        "박말순 고토 5포\n\n편옥자 상토 3포\n선우길 상토 1포",
    ],
)
def test_rows_that_start_with_listed_names_split(text: str) -> None:
    got = _parts(text)
    assert [d.customer.code for d in got][:2] == [PARK, PYEON]
    assert len(got) == (3 if "선우길" in text else 2)
    assert all(x.code and x.qty for d in got for x in d.lines)
    assert not any(_split_ask(d) for d in got)
    _kept(text)


@pytest.mark.parametrize(
    ("text", "names"),
    [
        ("박말순 고토 5포\n홍길동 상토 3포", ["박말순", "홍길동"]),
        ("박말순 고토 5포, 편옥자 상토 3포", ["박말순", "편옥자"]),
        ("박말순 고토 5포 / 편옥자 상토 3포", ["박말순", "편옥자"]),
        ("박말순 고토 5포 편옥자 상토 3포", ["박말순", "편옥자"]),
        ("박말순 고토 5포랑 편옥자 상토 3포", ["박말순", "편옥자"]),
        ("고토 5포\n편옥자 상토 3포", ["편옥자"]),
        ("박말순 고토 5포\n편옥자 부직포", ["박말순", "편옥자"]),
        ("박말순 고토 5포\n편옥자 것도 상토 3포", ["박말순", "편옥자"]),
        ("박말순 고토 5포\n편옥자도 같은 걸로", ["박말순", "편옥자"]),
        ("고토 5포\n편옥자도 똑같이 부탁해요", ["편옥자"]),
        ("박말순 고토 5포\n편옥자한테 상토 3포 보내 주세요", ["박말순", "편옥자"]),
        ("편옥자한테 상토 3포\n박말순한테 고토 5포 보내 주세요", ["편옥자", "박말순"]),
        ("박말순이요 고토 5포\n편옥자 상토 3포", ["박말순", "편옥자"]),
        ("박말순 고토 5포\n순이네 상토 3포", ["박말순", "순이네"]),
        ("박말순 고토 5포\n이장님 상토 3포", ["박말순", "이장님"]),
        ("박말순 고토 5포\n김씨 상토 3포", ["박말순", "김씨"]),
        ("박말순 고토 5포\n들녘농원 상토 3포", ["박말순", "들녘농원"]),
        ("박말순 고토 5포\n옆집 상토 3포", ["박말순", "옆집"]),
        ("박말순 고토 5포\n노일환 상토 3포", ["박말순", "노일환"]),
        ("박말순 고토 5포\n김순자 상토 3포", ["박말순", "김순자"]),
        ("박말순 고토 5포\n정춘자 상토 3포", ["박말순", "정춘자"]),
        ("박말순 고토 5포\n조점례 상토 3포", ["박말순", "조점례"]),
        ("박말순 고토 5포\n영수씨 상토 3포", ["박말순", "영수씨"]),
        ("박말순 고토 5포\n푸른골 상토 3포", ["박말순", "푸른골"]),
    ],
)
def test_unsure_texts_stay_one_card_and_ask(text: str, names: list[str]) -> None:
    (only,) = _parts(text)
    assert _split_ask(only) == names
    assert {"field": "ask.split", "msg": "손님마다 빈 줄로 띄우세요"} in P.validate(ref(), only)


@pytest.mark.parametrize(
    "text",
    [
        "박말순 고토 5포\n복합비료 3포",
        "박말순\n고토 5포\n편옥자네 창고로 보내 주세요",
        "박말순 고토 5포\n편옥자 소개로 연락드려요",
        "박말순\n편옥자 소개로 상토 3포 주문해요",
        "박말순 고토 5포 편옥자 거랑 같은 걸로",
        "박말순 상토 10포 - 박말순",
        "상토 10포\n박말순",
        "박말순 고토 5포\n원예용 상토 3포",
        "박말순 고토 5포\n추가로 상토 3포",
        "박말순 고토 5포\n지난번 상토 2포",
        "박말순 고토 5포\n이번주 상토 2포",
        "박말순 고토 5포\n이것도 상토 2포",
        "박말순 고토 5포\n남은것 상토 2포",
        "박말순 고토 5포\n차광막 상토 2포",
        "박말순 고토 5포\n방제약 상토 2포",
        "박말순 고토 5포\n모두다 상토 2포",
        "박말순 고토 5포\n우선은 상토 2포",
        "박말순 고토 5포\n최대한 상토 2포",
        "박말순 고토 5포\n전화후 상토 2포",
        "박말순 고토 5포\n배추씨 3봉",
        "박말순 고토 5포\n감자씨 상토 2포",
        "박말순 고토 5포\n오이씨 2봉",
        "박말순 고토 5포\n\n이번것 상토 2포",
        "박말순 고토 5포\n\n고추씨 2봉",
        "박말순 고토 5포\n검정 멀칭비닐 2롤",
        "박말순 고토 5포\n사장님 상토 3포도 부탁해요",
        "박말순 고토 5포\n편옥자 올림",
        "박말순 상토 3포\n박말순 고토 5포",
    ],
)
def test_one_customer_texts_neither_split_nor_ask(text: str) -> None:
    (only,) = _parts(text)
    assert not _split_ask(only)


def test_blank_line_texts_split_as_before() -> None:
    assert [d.customer.code for d in _parts(THREE)] == [PARK, "C005", PYEON]


def test_blank_line_before_an_unlisted_name_splits_as_the_guide_says() -> None:
    park, other = _parts("박말순 고토 5포\n\n홍길동 상토 3포")
    assert park.customer.code == PARK and other.customer.code is None
    assert not _split_ask(park) and not _split_ask(other)


def test_text_with_sender_heads_is_not_split_by_rows() -> None:
    text = "[김과장] [오전 9:00] 박말순 고토 5포\n편옥자 상토 3포"
    (only,) = _parts(text)
    assert _split_ask(only) == ["박말순", "편옥자"]


def test_one_customer_answer_opens_the_card() -> None:
    (only,) = _parts("박말순 고토 5포, 편옥자 상토 3포")
    assert only.asks
    only.asks[-1].answer = "one"
    assert not [m for m in P.validate(ref(), only) if m["field"].startswith("ask.")]


def test_order_made_later_asks_too() -> None:
    draft = P.parse(ref(), "박말순 고토, 편옥자 상토 취소", today=TODAY)
    assert draft.kind == "cancel"
    P.set_kind(ref(), draft, "order", [])
    assert _split_ask(draft) == ["박말순", "편옥자"]


@pytest.mark.parametrize(
    "text",
    [
        "박말순 고토 3포\n기사님 혼자면 안 돼요 2명 와야 해요",
        "상토 3포\n부탁드립니다\n들녘상회 김하나 드림",
    ],
)
def test_a_driver_or_a_signature_is_not_another_customer(text: str) -> None:
    (only,) = _parts(text)
    assert not _split_ask(only)


def test_a_listed_customers_own_signature_is_not_a_second_order() -> None:
    (only,) = _parts("상토 3포\n부탁드립니다\n푸른골 고추작목반 노일환 드림")
    assert not _split_ask(only)
    (only,) = _parts("상토 3포\n- 푸른골 고추작목반 노일환")
    assert not _split_ask(only)
