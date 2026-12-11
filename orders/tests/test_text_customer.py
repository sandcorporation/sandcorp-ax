"""머리줄 없는 붙여넣기: 글 안의 거래처 이름(#46)과 빈 줄로 나뉜 여러 문자(#45). DB 없음."""

import json
from functools import cache
from pathlib import Path

import pytest

from orders import parser as P

DATA = Path(__file__).parent / "data" / "reference.json"
TODAY = "2026-04-14"


@cache
def ref() -> P.Reference:
    return P.reference_from_dict(json.loads(DATA.read_text()))


def _code(name: str) -> str:
    return next(c.code for c in ref().customers if c.name == name)


@pytest.mark.parametrize(
    ("text", "name"),
    [
        ("사장님 박말순이요 상토 삼십포 내일 보내주세요", "박말순"),
        ("두물 마늘작목반입니다 진딧물약 세병 부탁드려요", "두물 마늘작목반"),
        ("상토 삼십포 보내주세요 - 박말순", "박말순"),
    ],
)
def test_exact_customer_name_in_text_fills_customer(text: str, name: str) -> None:
    draft = P.parse(ref(), text, today=TODAY)
    assert draft.customer.code == _code(name)


def test_name_inside_a_longer_name_is_not_a_second_customer() -> None:
    draft = P.parse(ref(), "천기봉(두물) 입니다 상토 두포", today=TODAY)
    assert draft.customer.code == _code("천기봉(두물)")


def test_same_name_twice_in_list_gives_both_as_candidates() -> None:
    draft = P.parse(ref(), "김영수입니다 상토 두포", today=TODAY)
    assert draft.customer.code is None
    assert len(draft.customer.candidates) == 2


THREE = (
    "사장님 박말순이요 상토 삼십포 내일 보내주세요\n"
    "\n"
    "두물 마늘작목반입니다 진딧물약 세병 부탁드려요\n"
    "\n"
    "편옥자예요\n"
    "\n"
    "고추 비닐 두롤도 같이요"
)


def test_blank_line_separated_texts_from_different_customers_split() -> None:
    parts = P.split_paste(THREE, ref())
    assert len(parts) == 3
    drafts = [P.parse(ref(), p, today=TODAY) for p in parts]
    assert [d.customer.code for d in drafts] == [
        _code("박말순"),
        _code("두물 마늘작목반"),
        _code("편옥자"),
    ]
    assert "고추 비닐" in parts[2]  # 이름 없는 문단은 앞 문자에 붙는다


def test_blank_line_inside_one_text_stays_one() -> None:
    one = "사장님 안녕하세요\n\n박말순이요 상토 삼십포 보내주세요\n\n감사합니다"
    assert P.split_paste(one, ref()) == [one]


def test_browser_paste_with_crlf_still_splits() -> None:
    parts = P.split_paste(THREE.replace("\n", "\r\n"), ref())
    assert len(parts) == 3
    drafts = [P.parse(ref(), p, today=TODAY) for p in parts]
    assert [d.customer.code for d in drafts] == [
        _code("박말순"),
        _code("두물 마늘작목반"),
        _code("편옥자"),
    ]


def test_blank_line_texts_without_names_stay_one() -> None:
    raw = "상토 삼십포 보내주세요\r\n\r\n진딧물약 세병도요"
    assert len(P.split_paste(raw, ref())) == 1


@pytest.mark.parametrize(
    ("text", "code", "qty"),
    [
        ("들찬 복합비료 21-17-17 두포 보내주세요", "F01", 2),
        ("들찬 복합비료 21-17-17 보내주세요", "F01", None),
        ("고추 지주대 120cm 세묶음", "M04", 3),
        ("들찬 NK 웃거름 18-0-16 5포", "F02", 5),
        ("복합비료 21-17-17 2포 주세요", "F01", 2),
    ],
)
def test_numbers_inside_product_names_are_not_quantities(
    text: str, code: str, qty: int | None
) -> None:
    """품목 이름에 든 숫자는 수량이 아니다 — 목록 이름 그대로(#71)·별칭 뒤(#160)."""
    (line,) = P.parse(ref(), text, today=TODAY).lines
    assert (line.code, line.qty) == (code, qty)
