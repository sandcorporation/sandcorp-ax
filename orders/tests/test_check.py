"""대조의 표 시험. 명세 #438 「품목을 정하는 차례」「대조」의 문장마다 한 줄 이상.

DB·AI 를 쓰지 않는다.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Any

import pytest

from orders import amounts
from orders.check import (
    MANY_SPEAKERS,
    Bought,
    Context,
    Customer,
    Known,
    PastLine,
    PastOrder,
    Product,
    Received,
    SaidWord,
    check,
    loose_lines,
    missed_lines,
)
from orders.draft import DATE_GUESSED, draft_from_dict, draft_to_dict
from orders.wordmap import Found, Hit

CUSTOMERS = (
    Customer("C1", "행복식당", "김지어", "010-0000-1001"),
    Customer("C2", "바다분식", "", "010-0000-1002"),
    Customer("C3", "달빛식당"),
    Customer("C4", "달빛식당"),
)
PRODUCTS = (
    Product("P01", "찰보리", "10kg", "포", 1000),
    Product("P02", "찹쌀", "10kg", "포"),
    Product("P03", "찹쌀", "20kg", "포"),
    Product("P04", "흑미", "1kg", "박스", pack_per=10, pack_piece="봉"),
    Product("P05", "백미", "20kg", "포"),
    Product("W01", "흰콩", "", "봉"),
    Product("W02", "흰깨", "", "봉"),
)
RECEIVED = Received(date="2026-12-14", at="2026-12-14 09:00")
ALL = tuple(p.code for p in PRODUCTS)


def bought(*codes: str) -> Context:
    """최근에 산 것부터. 날짜는 12/1, 11/1, …."""
    return Context(
        bought=tuple(
            Bought(c, 2, f"2026-{12 - i:02d}-01", 3, "포", f"row-{c}") for i, c in enumerate(codes)
        ),
        recent=tuple(
            PastOrder(f"2026-{12 - i:02d}-01", (PastLine(f"row-{c}", c, 3, "포"),))
            for i, c in enumerate(codes)
        ),
    )


def hits(code: str, source: str = "staff", *, ratio: float | None = None) -> Hit:
    return Hit(f"w-{code}", code, source, ratio)


def found(
    own: tuple[Hit, ...] = (), common: tuple[Hit, ...] = (), others: tuple[str, ...] = ()
) -> Found:
    return Found(own, common, others)


def q(value: float | str, quote: str, line: int = 2) -> dict[str, Any]:
    return {"value": value, "line": line, "quote": quote}


def at(quote: str, line: int = 2, **extra: Any) -> dict[str, Any]:
    return {"line": line, "quote": quote, **extra}


def item(said: str, *matches: str, line: int = 2, **extra: Any) -> dict[str, Any]:
    code = next(iter(matches), None)
    return {"said": at(said, line), "code": code, "matches": [*matches], **extra}


@dataclass
class Row:
    name: str
    text: str
    want: dict[str, Any]
    items: list[Any] = field(default_factory=list)
    case: dict[str, Any] = field(default_factory=dict)
    known: dict[str, Any] = field(default_factory=dict)


def order(body: str) -> str:
    return f"행복식당\n{body}"


ME = {"customer": at("행복식당", 1)}


def one(name: str, body: str, row: dict[str, Any], want: dict[str, Any], **known: Any) -> Row:
    """품목 한 줄. 글에 「2포」가 있고 수량을 따로 주지 않았으면 그 수량을 읽은 것으로 한다."""
    if "2포" in body and not row.keys() & {"qty", "places", "as_before"}:
        row = {**row, "qty": q(2, "2포")}
    return Row(name, order(body), want, [row], ME, known)


TABLE = [
    # ── 품목을 정하는 차례 ──
    one(
        "그 거래처가 쓰는 말",
        "보리쌀 2포",
        item("보리쌀"),
        {"code": "P01", "mark": "", "cands": []},
        words={"보리쌀": found(own=(hits("P01"),))},
    ),
    one("기준 자료의 이름", "찰보리 2포", item("찰보리"), {"code": "P01", "mark": ""}),
    one(
        "전체 층의 한 코드",
        "보리 2포",
        item("보리"),
        {"code": "P01", "mark": ""},
        words={"보리": found(common=(hits("P01"),))},
    ),
    one(
        "지난 주문과 달라도 글이 앞선다",
        "찰보리 2포",
        item("찰보리"),
        {"code": "P01", "mark": ""},
        context=bought("P05"),
    ),
    one(
        "단어지도의 말이 다른 품목의 이름 → 쓰던 말",
        "백미 2포",
        item("백미"),
        {"code": "P01", "mark": "쓰던 말", "lask": []},
        words={"백미": found(own=(hits("P01"),))},
    ),
    one(
        "맞을 수 있는 산 품목이 더 있으면 → 쓰던 말",
        "보리 2포",
        item("보리", "P01", "P05"),
        {"code": "P01", "mark": "쓰던 말", "lask": []},
        words={"보리": found(own=(hits("P01"),))},
        context=bought("P05"),
    ),
    one(
        "AI 가 제안한 말로 찾은 값 → AI가 이음",
        "보리 2포",
        item("보리"),
        {"code": "P01", "mark": "AI가 이음"},
        words={"보리": found(common=(hits("P01", "ai"),))},
    ),
    one(
        "AI 가 제안한 말이 지난 주문과 다르면 묻는다",
        "보리 2포",
        item("보리", "P05"),
        {"code": None, "cands": ["P01", "P05"], "lask": ["code"]},
        words={"보리": found(common=(hits("P01", "ai"),))},
        context=bought("P05"),
    ),
    one(
        "앞선 층의 코드가 여럿이면 지난 주문으로 좁힌다",
        "보리 2포",
        item("보리"),
        {"code": "P05", "mark": "지난 주문 12/1"},
        words={
            "보리": found(
                own=(
                    hits("P01"),
                    hits("P05"),
                )
            )
        },
        context=bought("P05"),
    ),
    one(
        "좁히지 못하면 묻고, 다른 거래처의 말은 보기로만",
        "보리 2포",
        item("보리"),
        {"code": None, "cands": ["P01", "P05", "W01"], "lask": ["code"]},
        words={
            "보리": found(
                own=(
                    hits("P01"),
                    hits("P05"),
                ),
                others=("W01",),
            )
        },
    ),
    one(
        "다른 거래처의 말은 값을 채우지 않는다",
        "보리 2포",
        item("보리"),
        {"code": None, "cands": ["W01"]},
        words={"보리": found(others=("W01",))},
    ),
    one(
        "지난 주문에 맞는 것이 하나 → 지난 주문 <날짜>",
        "하얀거 2포",
        item("하얀거", "W01", "W02"),
        {"code": "W02", "mark": "지난 주문 12/1", "past": "row-W02"},
        context=bought("W02"),
    ),
    one(
        "지난 주문에 여럿 → 그것들만 최근 순으로",
        "하얀거 2포",
        item("하얀거", "W01", "W02", "P05"),
        {
            "code": None,
            "cands": ["W02", "W01"],
            "lask": ["code", "qty"],
        },  # 「포」는 흰콩의 단위가 아니다
        context=bought("W02", "W01"),
    ),
    one(
        "지난 주문에 없고 후보에 하나 → AI가 이음",
        "하얀거 2포",
        item("하얀거", "W01"),
        {"code": "W01", "mark": "AI가 이음", "source": "하얀거"},
        shown=ALL,
    ),
    one(
        "후보를 잘랐으면 확정하지 않고 첫 보기로 묻는다",
        "하얀거 2포",
        item("하얀거", "W01"),
        {"code": None, "cands": ["W01"], "lask": ["code", "qty"]},
        shown=ALL,
        cut=True,
    ),
    one(
        "여럿이면 AI 의 물음과 문안으로 묻는다",
        "하얀거 2포",
        item("하얀거", "W01", "W02", question={"text": "콩인가요 깨인가요?", "reply": "콩요?"}),
        {"code": None, "cands": ["W01", "W02"], "question": ("콩인가요 깨인가요?", "콩요?")},
        shown=ALL,
    ),
    one("없으면 묻는다", "하얀거 2포", item("하얀거"), {"code": None, "lask": ["code"]}),
    # ── 맞는 것이 하나 ──
    one(
        "이름이 같고 규격만 다른 것이 산 목록에 있으면 묻는다",
        "그 찹 2포",
        item("찹", "P02"),
        {"code": None, "cands": ["P02", "P03"]},
        context=bought("P02", "P03"),
    ),
    one(
        "이름이 같고 규격만 다른 것이 후보에 있으면 묻는다",
        "그 찹 2포",
        item("찹", "P02"),
        {"code": None, "cands": ["P02", "P03"]},
        shown=ALL,
    ),
    one(
        "find 가 같은 말로 찾는 것이 더 있으면 묻는다",
        "하얀거 2포",
        item("하얀거", "W01"),
        {"code": None, "cands": ["W01", "W02"]},
        words={"하얀거": found(others=("W02",))},
        shown=ALL,
    ),
    one(
        "이름이 같은 두 규격은 묻는다",
        "찹쌀 2포",
        item("찹쌀", "P02"),
        {"code": None, "cands": ["P02", "P03"]},
    ),
    one(
        "적힌 규격이 가르면 채운다",
        "찹쌀 20키로짜리 2포",
        item("찹쌀", "P03", spec=at("20키로짜리")),
        {"code": "P03", "qty": 2},
    ),
    one(
        "적힌 규격이 다르면 이름이 맞아도 묻는다",
        "찰보리 120kg 2포",
        item("찰보리", "P01", spec=at("120kg")),
        {"code": None, "cands": ["P01"], "lask": ["code"]},
    ),
    # ── 인용·근거 ──
    one(
        "인용이 그 건의 줄에 없으면 묻는다",
        "찰보리 2포",
        item("현미", "P01"),
        {"code": None, "lask": ["code"]},
    ),
    one(
        "그 거래처의 단어지도에 없는 줄을 근거로 대면 묻는다",
        "보리 2포",
        item("보리", "P01", word="w-999"),
        {"code": None, "cands": ["P01"], "lask": ["code"]},
        words={"보리": found(common=(hits("P01"),))},
    ),
    one(
        "그 거래처의 지난 주문에 없는 줄을 근거로 대면 묻는다",
        "보리 2포",
        item("보리", "P05", past="row-999"),
        {"code": None, "lask": ["code"]},
        context=bought("P05"),
    ),
    one(
        "적힌 말이 품목 이름 그대로면 없는 근거는 버리고 채운다",
        "찰보리 2포",
        item("찰보리", word="w-999", past="row-999"),
        {"code": "P01", "lask": [], "past": ""},
    ),
    one(
        "적힌 말이 그 거래처의 말이면 없는 근거는 버리고 채운다",
        "보리쌀 2포",
        item("보리쌀", "P01", past="row-999"),
        {"code": "P01", "lask": []},
        words={"보리쌀": found(own=(hits("P01"),))},
    ),
    one(
        "이름이 같고 규격만 다른 품목이 있으면 없는 근거는 규격이 적혀도 묻는다",
        "찹쌀 20kg 2포",
        item("찹쌀", "P03", spec=at("20kg"), past="row-999"),
        {"code": None, "lask": ["code"]},
    ),
    one(
        "다른 거래처가 다른 품목으로 쓰는 말이면 없는 근거는 묻는다",
        "찰보리 2포",
        item("찰보리", past="row-999"),
        {"code": None, "lask": ["code"]},
        words={"찰보리": found(others=("W01",))},
    ),
    one(
        "있는 근거는 남는다",
        "찰보리 2포",
        item("찰보리", word="w-1"),
        {"code": "P01", "lask": []},
        context=Context(words=(SaidWord("w-1", "보리", "P01"),)),
    ),
    one(
        "기준 자료에 없는 코드는 쓰지 않는다",
        "하얀거 2포",
        item("하얀거", "ZZZ"),
        {"code": None, "cands": []},
        shown=("ZZZ",),
    ),
    # ── 수량 ──
    one(
        "하나뿐인 수와 같으면 채운다",
        "찰보리 2포",
        item("찰보리", qty=q(2, "2포"), unit=q("포", "포")),
        {"qty": 2, "unit": "포", "lask": []},
    ),
    one("한글 수", "찰보리 두 포", item("찰보리", qty=q(2, "두 포")), {"qty": 2}),
    one("열 단위 한글 수", "찰보리 스물다섯", item("찰보리", qty=q(25, "스물다섯")), {"qty": 25}),
    one(
        "수가 둘이면 묻는다",
        "찰보리 두세 포",
        item("찰보리", qty=q(3, "두세 포")),
        {"qty": None, "lask": ["qty"]},
    ),
    one("원문과 다른 수", "찰보리 2포", item("찰보리", qty=q(3, "2포")), {"qty": None}),
    one(
        "적힌 규격의 인용과 겹치면 묻는다",
        "찹쌀 20kg",
        item("찹쌀", spec=at("20kg"), qty=q(20, "20kg")),
        {"code": "P03", "qty": None, "lask": ["qty"]},
    ),
    one(
        "수와 단위가 규격과 같으면 묻는다(20kg 보내주세요)",
        "백미 20kg 보내주세요",
        item("백미", qty=q(20, "20kg"), unit=q("kg", "kg")),
        {"code": "P05", "qty": None, "lask": ["qty"]},
    ),
    one(
        "지난번처럼이면 지난 수량을 보기로",
        "찰보리 지난번처럼",
        item("찰보리", as_before=at("지난번처럼")),
        {"qty": None, "qopts": ["3포"], "ref_past": True},
        context=bought("P01"),
    ),
    one(
        "주문에 수량이 없으면 묻는다",
        "찰보리 주세요",
        item("찰보리"),
        {"qty": None, "lask": ["qty"]},
    ),
    one(
        "묶음 낱개는 코드가 환산한다",
        "흑미 20봉",
        item("흑미", qty=q(20, "20봉"), unit=q("봉", "봉")),
        {"qty": 2, "unit": "박스"},
    ),
    one(
        "단어지도의 배수로 환산한다",
        "찰보리 2말",
        item("찰보리", qty=q(2, "2말"), unit=q("말", "말")),
        {"qty": 4, "unit": "포"},
        unit_words={("말", "P01"): found(own=(Hit("u-1", "포", "staff", 2),))},
    ),
    one(
        "모르는 단위는 묻는다",
        "찰보리 2말",
        item("찰보리", qty=q(2, "2말"), unit=q("말", "말")),
        {"qty": None, "unit": None, "lask": ["qty"]},
    ),
    one(
        "적힌 단위를 AI 가 빠뜨리면 묻는다",
        "찰보리 3봉",
        item("찰보리", qty=q(3, "3봉")),
        {"qty": None, "lask": ["qty"]},
    ),
    one(
        "수의 가운데를 자른 인용은 믿지 않는다",
        "찰보리 15포",
        item("찰보리", qty=q(5, "5포")),
        {"qty": None, "lask": ["qty"]},
    ),
    one(
        "품목 말이 낱말의 일부면 묻는다",
        "찰보리 2포",
        item("보리"),
        {"code": None, "cands": ["P01"], "lask": ["code"]},
        words={"보리": found(own=(hits("P01"),))},
    ),
    one(
        "AI 가 단위를 안 줬는데 모르는 단위 말이 남으면 적힌 단위로 보고 묻는다(판)",
        "찰보리 3판",
        item("찰보리", qty=q(3, "3판")),
        {"qty": None, "unit": None, "lask": ["qty"]},
    ),
    one(
        "AI 가 단위를 안 줬는데 모르는 단위 말이 남으면 적힌 단위로 보고 묻는다(개)",
        "찰보리 3개",
        item("찰보리", qty=q(3, "3개")),
        {"qty": None, "unit": None, "lask": ["qty"]},
    ),
    one(
        "단위가 아예 없으면 단가표 단위로 채우고 표시한다",
        "찰보리 3",
        item("찰보리", qty=q(3, "3")),
        {"qty": 3, "unit": "포", "lask": [], "uflag": "단위 없음 — 단가표 단위(포)로 채움"},
    ),
    one(
        "AI 가 낸 단위와 수 뒤의 단위가 다르면 묻는다",
        "흑미 2박스",
        item("흑미", qty=q(2, "2박스"), unit=q("봉", "박스")),
        {"qty": None, "lask": ["qty"]},
    ),
    one(
        "AI 가 낸 단위의 근거가 원문에 없으면 묻는다",
        "찰보리 2",
        item("찰보리", qty=q(2, "2"), unit=q("포", "포")),
        {"qty": None, "lask": ["qty"]},
    ),
    one(
        "곳별 수량에 다른 단위가 적혔으면 묻는다",
        "흑미 본점 10봉 지점 10봉",
        item(
            "흑미",
            places={
                "each": False,
                "rows": [
                    at("본점 10봉", place="본점", qty=10),
                    at("지점 10봉", place="지점", qty=10),
                ],
            },
        ),
        {"qty": None, "lask": ["qty"]},
    ),
    # ── 두 줄·곳 ──
    Row(
        "한 말 인용이 품목 줄 둘이 되면 둘 다 묻는다",
        order("찰보리 2포"),
        {"codes": [None, None]},
        [item("찰보리"), item("찰보리")],
        ME,
    ),
    Row(
        "한 수량 인용이 품목 줄 둘이 되면 둘 다 묻는다",
        order("찰보리 백미 2포"),
        {"codes": ["P01", "P05"], "qtys": [None, None]},
        [item("찰보리", qty=q(2, "2포")), item("백미", qty=q(2, "2포"))],
        ME,
    ),
    Row(
        "같은 말이 두 번 적혔으면 두 줄이다",
        order("찰보리 2포, 찰보리 3포"),
        {"codes": ["P01", "P01"], "qtys": [2, 3]},
        [item("찰보리", qty=q(2, "2포")), item("찰보리", qty=q(3, "3포"))],
        ME,
    ),
    one(
        "곳마다는 코드가 합친다",
        "찰보리 본점 지점 2포씩",
        item(
            "찰보리",
            qty=q(2, "2포"),
            places={"each": True, "rows": [at("본점", place="본점"), at("지점", place="지점")]},
        ),
        {"qty": 4},
    ),
    one(
        "곳별 수량의 합",
        "찰보리 본점 2 지점 3",
        item(
            "찰보리",
            places={
                "rows": [
                    at("본점 2", place="본점", qty=2),
                    at("지점 3", place="지점", qty=3),
                ]
            },
        ),
        {"qty": 5, "lask": []},
    ),
    one(
        "곳별 합이 수량과 다르면 묻는다",
        "찰보리 6포 본점 2 지점 3",
        item(
            "찰보리",
            qty=q(6, "6포"),
            places={
                "rows": [
                    at("본점 2", place="본점", qty=2),
                    at("지점 3", place="지점", qty=3),
                ]
            },
        ),
        {"qty": None, "lask": ["qty"]},
    ),
    # ── 거래처 ──
    Row("이름이 맞으면 채운다", "행복식당이요", {"customer": "C1", "cmark": ""}, case=ME),
    Row(
        "담당자 이름과 존칭",
        "김지어 사장님",
        {"customer": "C1"},
        case={"customer": at("김지어 사장님", 1)},
    ),
    Row(
        "전화번호",
        "010 0000 1002 입니다",
        {"customer": "C2"},
        case={"party": {"phone": at("010 0000 1002", 1)}},
    ),
    Row(
        "단어지도의 거래처 말",
        "행복이네요",
        {"customer": "C1"},
        case={"customer": at("행복이네", 1)},
        known={"customer_words": {"행복이네": found(common=(hits("C1"),))}},
    ),
    Row(
        "이름과 전화가 다른 곳을 가리키면 묻는다",
        "행복식당 010-0000-1002",
        {"customer": None, "copts": ["C1", "C2"], "asks": ["customer"]},
        case={**ME, "party": {"phone": at("010-0000-1002", 1)}},
    ),
    Row(
        "같은 이름의 두 거래처는 묻는다",
        "달빛식당",
        {"customer": None, "copts": ["C3", "C4"]},
        case={"customer": at("달빛식당", 1)},
    ),
    Row(
        "AI 가 짐작한 것은 보기로만",
        "행복네",
        {"customer": None, "copts": ["C1"], "asks": ["customer"]},
        case={"customer": at("행복네", 1, code="C1")},
    ),
    Row(
        "거래처 말이 없고 보낸 사람 이력만 맞으면 채우고 표시",
        "찰보리",
        {"customer": "C2", "cmark": "보낸 사람", "asks": []},
        known={"sender_codes": ("C2",)},
    ),
    Row(
        "거래처 말이 있는데 안 맞으면 이력으로 채우지 않는다",
        "별빛식당",
        {"customer": None, "copts": ["C2"]},
        case={"customer": at("별빛식당", 1)},
        known={"sender_codes": ("C2",)},
    ),
    Row(
        "거래처를 하지 않는 일로 두면 비운다",
        "행복식당",
        {"customer": None, "copts": []},
        case=ME,
        known={"skip": frozenset({"customer"})},
    ),
    # ── 배송일 ──
    Row(
        "적힌 월·일",
        "12월 17일",
        {"day": "2026-12-17", "flag": "", "asks": ["customer"]},
        case={"delivery": [at("12월 17일", 1, date="2026-12-17")]},
    ),
    Row(
        "풀어 쓴 날은 인용과 나란히",
        "내일 주세요",
        {"day": "2026-12-15", "flag": "「내일」 → 12/15 화"},
        case={"delivery": [at("내일", 1, date="2026-12-15")]},
    ),
    Row(
        "적힌 숫자와 다르면 묻는다",
        "12/17",
        {"day": "", "asks": ["customer", "delivery"]},
        case={"delivery": [at("12/17", 1, date="2026-12-18")]},
    ),
    Row(
        "60일 밖이면 묻는다",
        "3월 2일",
        {"day": "", "asks": ["customer", "delivery"]},
        case={"delivery": [at("3월 2일", 1, date="2027-03-02")]},
    ),
    Row(
        "날짜가 여럿이면 묻는다",
        "17일 아니면 18일",
        {"day": "", "asks": ["customer", "delivery"], "dopts": ["2026-12-17", "2026-12-18"]},
        case={
            "delivery": [at("17일", 1, date="2026-12-17"), at("18일", 1, date="2026-12-18")],
        },
    ),
    Row(
        "날짜 말이 없는 주문은 다음날",
        "찰보리",
        {"day": "2026-12-15", "flag": DATE_GUESSED},
    ),
    Row("문의는 다음날로 채우지 않는다", "찰보리 있나요", {"day": ""}, case={"kind": "inquiry"}),
    # ── 쓰이지 않은 원문 ──
    Row(
        "값의 인용을 뺀 나머지와 까닭",
        "행복식당입니다 안녕하세요\n찰보리 2포 아 그리고 저번 것 별로였어요",
        {
            "unused": [
                (1, "입니다 안녕하세요", "인사"),
                (2, "아 그리고 저번 것 별로였어요", ""),
            ]
        },
        [item("찰보리", qty=q(2, "2포"))],
        {**ME, "unused": [at("입니다 안녕하세요", 1, why="인사")]},
    ),
]


# ── 평가에서 말없이 틀렸던 답(#449) ── 답은 추정해 흉내 낸 것이다.

_BOTTLED = (*PRODUCTS, Product("S01", "생수", "500ml", "박스", pack_per=20, pack_piece="병"))


# 「개」는 단위이기도 하고 규격 속에서 낱개를 세는 말이기도 하다.
_COUNTED = (
    *PRODUCTS,
    Product("G01", "통", "소", "개"),
    Product("G02", "통", "대", "개"),
    Product("G03", "빨대", "500개", "박스"),
)


def _chat(name: str, body: str, day: dict[str, Any], want: dict[str, Any]) -> Row:
    """머리줄 날짜(12/13)가 접수한 날(12/14)보다 앞선 대화."""
    text = f"[행복식당] [2026-12-13 오후 6:10] {body} 찰보리 2포"
    case = {**ME, "date": q("2026-12-13", "2026-12-13", 1), "delivery": [day]}
    return Row(name, text, want, [item("찰보리", line=1, qty=q(2, "2포", 1))], case)


def _bottles(name: str, said_line: int, want: dict[str, Any]) -> Row:
    row = item("생수", "S01", line=said_line, qty=q(40, "40병"), unit=q("병", "병"))
    return Row(name, order("생수 40병"), want, [row], ME, {"products": _BOTTLED})


TABLE += [
    _chat(
        "머리줄 날이 아니라 접수한 날에서 센 「내일」은 묻는다",
        "내일",
        {"line": 1, "quote": "내일", "from": "2026-12-14", "date": "2026-12-15"},
        {"day": "", "asks": ["delivery"], "flag": "「내일」"},
    ),
    _chat(
        "머리줄이 앞선 날인데 어디서 셌는지 없는 「내일」은 묻는다",
        "내일",
        {"line": 1, "quote": "내일", "date": "2026-12-15"},
        {"day": "", "asks": ["delivery"]},
    ),
    _chat(
        "머리줄 날에서 센 「내일」은 채운다",
        "내일",
        {"line": 1, "quote": "내일", "from": "2026-12-13", "date": "2026-12-14"},
        {"day": "2026-12-14", "asks": []},
    ),
    _chat(
        "적힌 날은 센 곳을 보지 않는다",
        "12월 18일",
        {"line": 1, "quote": "12월 18일", "from": "2026-12-14", "date": "2026-12-18"},
        {"day": "2026-12-18", "asks": []},
    ),
    Row(
        "뒤에서 다시 말한 품목을 그대로 두면 묻는다",
        order("찰보리 2포\n참 찰보리 말고 백미 2포요"),
        {"codes": [None, "P05"], "qtys": [2, 2], "lask": ["code"], "cands": ["P01"]},
        [item("찰보리", qty=q(2, "2포")), item("백미", line=3, qty=q(2, "2포", 3))],
        ME,
    ),
    Row(
        "같은 말로 수량을 고쳐 적은 것은 묻지 않는다",
        order("찰보리 2포\n아니 찰보리 3포"),
        {"codes": ["P01"], "qtys": [3]},
        [item("찰보리", qty=q(3, "3포", 3))],
        ME,
    ),
    Row(
        "인사에 다시 나온 품목 말은 묻지 않는다",
        order("찰보리 2포\n찰보리 늘 감사합니다"),
        {"codes": ["P01"]},
        [item("찰보리", qty=q(2, "2포"))],
        {**ME, "unused": [at("찰보리 늘 감사합니다", 3, why="인사")]},
    ),
    _bottles(
        "품목을 못 정했는데 낱개로 적은 수량은 비우고 묻는다",
        1,  # 품목 말의 줄을 틀리게 낸 답
        {"code": None, "qty": None, "unit": None, "lask": ["code", "qty"]},
    ),
    _bottles(
        "낱개로 적은 수량은 단가표 단위로 바꾼다", 2, {"code": "S01", "qty": 2, "unit": "박스"}
    ),
    one(
        "품목을 못 정해도 단가표 단위로 적은 수량은 남긴다",
        "콩 3봉",
        item("콩", "W01", "W02", qty=q(3, "3봉"), unit=q("봉", "봉")),
        {"code": None, "qty": 3, "unit": "봉", "lask": ["code"]},
    ),
    Row(
        "맞는 품목이 없는 줄의 낱개 세는 단위는 묻고 수량은 남긴다",
        order("그 흰 거 3개"),
        {
            "code": None,
            "qty": 3,
            "unit": None,
            "uflag": "「개」 단위를 확인",
            "lask": ["code", "qty"],
        },
        [item("그 흰 거", qty=q(3, "3개"), unit=q("개", "개"))],
        ME,
        {"products": _COUNTED},
    ),
    Row(
        "후보의 단위가 갈리는 낱개 세는 단위는 하나와 같아도 묻는다",
        order("콩 3개"),
        {"code": None, "qty": 3, "unit": None, "lask": ["code", "qty"]},
        [item("콩", "W01", "G01", qty=q(3, "3개"), unit=q("개", "개"))],
        ME,
        {"products": _COUNTED},
    ),
    one(
        "후보의 단가표 단위에 없는 단위는 수량도 비우고 묻는다",
        "콩 3개",
        item("콩", "W01", "W02", qty=q(3, "3개"), unit=q("개", "개")),
        {"code": None, "qty": None, "unit": None, "lask": ["code", "qty"]},
    ),
    one(
        "환산을 모르는 단위는 수량도 비우고 묻는다",
        "찰보리 한 가마니",
        item("찰보리", "P01", qty=q(1, "한 가마니"), unit=q("가마니", "가마니")),
        {"code": "P01", "qty": None, "unit": None, "lask": ["qty"]},
    ),
    one(
        "묶음으로 나누어떨어지지 않는 낱개는 수량도 비우고 묻는다",
        "흑미 3봉",
        item("흑미", "P04", qty=q(3, "3봉"), unit=q("봉", "봉")),
        {"code": "P04", "qty": None, "unit": None, "lask": ["qty"]},
    ),
    one(
        "나누어떨어지는 낱개는 바꿔 채운다",
        "흑미 20봉",
        item("흑미", "P04", qty=q(20, "20봉"), unit=q("봉", "봉")),
        {"code": "P04", "qty": 2, "unit": "박스", "lask": []},
    ),
    one(
        "후보의 단위가 갈려도 낱개를 세지 않는 단위는 채운다",
        "콩 2포",
        item("콩", "W01", "P01", qty=q(2, "2포"), unit=q("포", "포")),
        {"code": None, "qty": 2, "unit": "포", "lask": ["code"]},
    ),
    Row(
        "후보가 모두 그 단위로 팔면 채운다",
        order("통 3개"),
        {"code": None, "qty": 3, "unit": "개", "lask": ["code"]},
        [item("통", "G01", "G02", qty=q(3, "3개"), unit=q("개", "개"))],
        ME,
        {"products": _COUNTED},
    ),
    one(
        "다른 거래처가 다른 품목으로 쓰는 말은 지난 주문으로 잇지 않는다",
        "보리 2포",
        item("보리", "P05"),
        {"code": None, "cands": ["P05", "W01", "W02"], "lask": ["code"]},
        words={"보리": found(others=("W01", "W02"))},
        context=bought("P05"),
    ),
    one(
        "다른 거래처가 다른 품목으로 쓰는 말은 AI 가 이어도 묻는다",
        "보리 2포",
        item("보리", "P05"),
        {"code": None, "cands": ["P05", "W01"]},
        words={"보리": found(others=("W01",))},
        shown=ALL,
    ),
    one(
        "다른 거래처도 같은 품목으로 쓰는 말은 지난 주문으로 채운다",
        "보리 2포",
        item("보리", "P05"),
        {"code": "P05", "mark": "지난 주문 12/1"},
        words={"보리": found(others=("P05",))},
        context=bought("P05"),
    ),
]


# ── 근거의 줄이나 글자를 비운 답 ──
def _unbacked_row(name: str, want: dict[str, Any], **claims: Any) -> Row:
    """「찰보리 2포 … 내일」. `claims` 가 건 읽기의 칸을 바꾼다."""
    case = {**ME, "delivery": [_TOMORROW], **claims}
    return Row(name, order("찰보리 2포 내일"), want, [item("찰보리", qty=q(2, "2포"))], case)


_TOMORROW = {"line": 2, "quote": "내일", "from": "2026-12-14", "date": "2026-12-15"}
_NO_LINE = {"line": None, "quote": "내일", "from": "2026-12-14", "date": "2026-12-15"}
_FILLED = {"customer": "C1", "day": "2026-12-15", "codes": ["P01"], "qtys": [2], "asks": []}
_HISTORY = {"sender_codes": ("C2",)}

TABLE += [
    _unbacked_row("근거를 다 적은 답은 채운다", _FILLED),
    _unbacked_row(
        "받은 날의 근거가 비고 접수한 날과 다르면 「내일」은 묻는다",
        {"day": "", "asks": ["delivery"], "flag": "「내일」"},
        date={"line": None, "quote": "12월 10일", "value": "2026-12-10"},
    ),
    _unbacked_row(
        "받은 날의 근거가 비었어도 접수한 날과 같으면 「내일」을 채운다",
        _FILLED,
        date={"line": 1, "quote": None, "value": "2026-12-14"},
    ),
    _unbacked_row(
        "배송일의 근거가 비면 기본값으로 덮지 않고 묻는다",
        {"day": "", "asks": ["delivery"], "flag": "배송일 근거를 원문에서 찾지 못함"},
        delivery=[_NO_LINE],
    ),
    Row(
        "거래처 근거가 반쪽이면 보낸 사람 이력으로 채우지 않는다",
        "행복식당",
        {"customer": None, "copts": ["C2"], "asks": ["customer"]},
        case={"customer": {"line": None, "quote": "행복식당"}},
        known=_HISTORY,
    ),
    Row(
        "거래처를 부르는 말이 없다는 빈 근거는 이력으로 채운다",
        "찰보리",
        {"customer": "C2", "cmark": "보낸 사람", "asks": []},
        case={"customer": {"line": None, "quote": None, "code": "C2"}},
        known=_HISTORY,
    ),
    Row(
        "품목 말의 근거가 비면 품목을 묻는다",
        order("찰보리 2포"),
        {"code": None, "lask": ["code"]},
        [{**item("찰보리", "P01", qty=q(2, "2포")), "said": {"line": None, "quote": "찰보리"}}],
        ME,
    ),
    one(
        "규격의 근거가 반쪽이면 품목을 정하지 않는다",
        "백미 10kg 2포",
        item("백미", "P05", spec={"line": None, "quote": "10kg"}),
        {"code": None, "cands": ["P05"], "lask": ["code"]},
    ),
    one(
        "수량 근거가 비면 수량을 묻는다",
        "찰보리 2포",
        item("찰보리", qty={"line": None, "quote": "2포", "value": 2}),
        {"qty": None, "lask": ["qty"]},
    ),
    one(
        "단위 근거가 비면 수량을 묻는다",
        "찰보리 2포",
        item("찰보리", qty=q(2, "2포"), unit={"line": 2, "quote": None, "value": "포"}),
        {"qty": None, "lask": ["qty"]},
    ),
    one(
        "곳마다의 곳 하나라도 근거가 비면 곱하지 않는다",
        "찰보리 본점 지점 2포씩",
        item(
            "찰보리",
            qty=q(2, "2포"),
            places={
                "each": True,
                "rows": [at("본점", place="본점"), {"line": None, "place": "지점"}],
            },
        ),
        {"qty": None, "lask": ["qty"]},
    ),
]

# ── 원문에 없는 인용 ──
_NOT_THERE = {**_TOMORROW, "quote": "모레"}
TABLE += [
    _unbacked_row(
        "원문에 없는 인용의 배송일은 기본값으로 덮지 않고 묻는다",
        {"day": "", "asks": ["delivery"], "flag": "배송일 근거를 원문에서 찾지 못함"},
        delivery=[_NOT_THERE],
    ),
    _unbacked_row(
        "담은 것이 없는 배송일 칸은 읽은 것이 없는 것이다 — 글의 「내일」을 묻는다",
        {"day": "", "asks": ["delivery"], "flag": "「내일」"},
        delivery=[{"line": None, "quote": None, "date": None}],
    ),
    Row(
        "원문에 없는 인용의 거래처는 이력이 하나여도 묻는다",
        "찰보리",
        {"customer": None, "copts": ["C2"], "asks": ["customer"]},
        case={"customer": at("별빛식당", 1)},
        known=_HISTORY,
    ),
    Row(
        "원문에 없는 인용의 전화는 이력으로 채우지 않는다",
        "찰보리",
        {"customer": None, "asks": ["customer"]},
        case={"party": {"phone": at("010-9999-0000", 1)}},
        known=_HISTORY,
    ),
    Row(
        "거래처 인용이 원문에 없어도 원문의 전화가 맞으면 채운다",
        "010-0000-1001",
        {"customer": "C1", "asks": []},
        case={"customer": at("별빛식당", 1), "party": {"phone": at("010-0000-1001", 1)}},
        known=_HISTORY,
    ),
]

# 실제 AI 가 낸 세 꼴: 품목을 못 정한 줄의 「개」
_THREE = q(3, "3개")
TABLE += [
    Row(
        f"품목을 못 정한 줄의 「개」는 묻는다 — {name}",
        order("그 흰 거 3개"),
        {"code": None, "unit": None, "uflag": "「개」 단위를 확인", "lask": ["code", "qty"]},
        [item("그 흰 거", qty=qty, unit=q("개", quote))],
        ME,
        {"products": _COUNTED},
    )
    for name, qty, quote in (
        ("단위의 인용이 수량과 같다", _THREE, "3개"),
        ("수량 안에 단위가 들었다", {**_THREE, "unit": "개"}, "개"),
        ("단위의 인용이 「개」다", _THREE, "개"),
    )
]


# ── 날짜 말이 있는데 배송일이 정해지지 않는 글(#457) ──

_ASKED = {"day": "", "asks": ["delivery"]}
_TOMORROWED = {"day": "2026-12-15", "asks": [], "flag": DATE_GUESSED}


def _dated(
    name: str,
    body: str,
    want: dict[str, Any],
    delivery: str = "",
    day: str = "",
    **case: Any,
) -> Row:
    """「찰보리 2포」 주문. `delivery`·`day` 는 AI 가 낸 배송일 인용과 푼 날."""
    if delivery:
        case["delivery"] = [{**at(delivery), "from": "2026-12-14", "date": day}]
    return Row(name, order(body), want, [item("찰보리", qty=q(2, "2포"))], {**ME, **case})


TABLE += [
    # 배송일을 안 냈다
    _dated("요일만 남으면 묻는다", "찰보리 2포 금요일에", {**_ASKED, "flag": "「금요일」"}),
    _dated("다음 주는 묻는다", "찰보리 2포 다음 주에", {**_ASKED, "flag": "「다음 주」"}),
    _dated(
        "AI 가 비고로 낸 날짜 말도 묻는다",
        "찰보리 2포, 금요일 도착",
        {**_ASKED, "flag": "「금요일」"},
        notes=[at("금요일 도착", date=None)],
    ),
    _dated("주문 이야기는 날짜 말이 아니다", "이번 주문은 찰보리 2포", _TOMORROWED),
    _dated("날 수를 세는 「일」은 날짜 말이 아니다", "찰보리 2포 3일치 1/2박스", _TOMORROWED),
    _dated(
        "배송지 속의 글자는 날짜 말이 아니다",
        "찰보리 2포\n월요일로 3-12",
        _TOMORROWED,
        party={"address": at("월요일로 3-12", 3)},
    ),
    Row(
        "거래처·품목 이름 속의 글자는 날짜 말이 아니다",
        "오늘식당\n내일우유 2포",
        {"day": "2026-12-15", "asks": []},
        [item("내일우유", qty=q(2, "2포"))],
        {"customer": at("오늘식당", 1)},
        {
            "customers": (Customer("C9", "오늘식당"),),
            "products": (Product("M1", "내일우유", "", "포"),),
        },
    ),
    Row(
        "대화 머리줄의 날짜는 줄마다 있어도 날짜 말이 아니다",
        "[행복식당] [2026-12-14 (월) 09:00] 찰보리 2포\n"
        "[행복식당] [2026-12-14 (월) 09:05] 부탁해요",
        _TOMORROWED,
        [item("찰보리", line=1, qty=q(2, "2포", 1))],
        {"customer": at("행복식당", 1), "date": q("2026-12-14", "2026-12-14", 1)},
    ),
    # 배송일을 냈다
    _dated(
        "인용 안의 두 날이 어긋나면 묻는다",
        "찰보리 2포 12월 17일 금요일",
        {**_ASKED, "dopts": ["2026-12-17"], "flag": "「12월 17일 금요일」 · 「금요일」"},
        "12월 17일 금요일",
        "2026-12-17",
    ),
    _dated(
        "둘 중 하나만 인용해 오면 묻는다",
        "찰보리 2포 내일이나 금요일",
        {**_ASKED, "dopts": ["2026-12-15"], "flag": "「내일」 · 「금요일」"},
        "내일",
        "2026-12-15",
    ),
    _dated(
        "요일과 다른 날을 골라 오면 묻는다",
        "찰보리 2포 금요일",
        _ASKED,
        "금요일",
        "2026-12-17",
    ),
    _dated("다음 주만 적힌 날은 묻는다", "찰보리 2포 다음 주에", _ASKED, "다음 주", "2026-12-23"),
    _dated(
        "다음 주의 요일은 채운다",
        "찰보리 2포 다음 주 금요일",
        {"day": "2026-12-25", "asks": []},
        "다음 주 금요일",
        "2026-12-25",
    ),
    _dated(
        "같은 날을 두 가지로 적으면 채운다",
        "찰보리 2포 금요일(18일)",
        {"day": "2026-12-18", "asks": []},
        "금요일(18일)",
        "2026-12-18",
    ),
    _dated(
        "인용 밖에 같은 날을 또 적으면 채운다",
        "찰보리 2포 18일 (금) 도착",
        {"day": "2026-12-18", "asks": []},
        "18일",
        "2026-12-18",
    ),
    _dated(
        "정정한 날짜 말은 견주지 않는다",
        "찰보리 2포 내일 아니 금요일",
        {"day": "2026-12-18", "asks": []},
        "금요일",
        "2026-12-18",
        unused=[at("내일 아니", why="정정됨")],
    ),
    _dated(
        "인사로 붙은 까닭은 빼 주지 않는다",
        "찰보리 2포 내일, 주말 잘 보내세요",
        _ASKED,
        "내일",
        "2026-12-15",
        unused=[at("주말 잘 보내세요", why="인사")],
    ),
]


def view(draft: Any) -> dict[str, Any]:
    lines = draft.lines
    out = {
        "customer": draft.customer.code,
        "cmark": draft.marks.get("customer", ""),
        "copts": draft.customer.candidates,
        "day": draft.delivery_date,
        "flag": draft.date_flag,
        "asks": [x.name for x in draft.questions],
        "dopts": next((x.options for x in draft.questions if x.name == "delivery"), []),
        "ref_past": draft.ref_past,
        "unused": [(u.line, u.text, u.why) for u in draft.unused],
        "codes": [x.code for x in lines],
        "qtys": [x.qty for x in lines],
    }
    if lines:
        line = lines[0]
        ask = next((x for x in line.questions if x.name == "code"), None)
        out |= {
            "code": line.code,
            "mark": line.marks.get("code", ""),
            "cands": line.item_cands,
            "lask": [x.name for x in line.questions],
            "qty": line.qty,
            "unit": line.unit,
            "uflag": line.unit_flag,
            "qopts": next((x.options for x in line.questions if x.name == "qty"), []),
            "question": (ask.text, ask.reply) if ask else None,
            "past": next((s.past for s in line.evidence.get("code", []) if s.past), ""),
            "source": next((s.quote for s in line.evidence.get("code", [])), ""),
        }
    return out


def run(row: Row) -> Any:
    case = {"first": 1, "last": len(row.text.split("\n")), "kind": "order", **row.case}
    known = Known(**{"customers": CUSTOMERS, "products": PRODUCTS, **row.known})
    return check(row.text, case, {"lines": row.items}, known, RECEIVED)


@pytest.mark.parametrize("row", TABLE, ids=[r.name for r in TABLE])
def test_check_table(row: Row) -> None:
    got = view(run(row))
    assert {key: got.get(key) for key in row.want} == row.want


def test_lines_outside_every_case_and_cancel_of_reading_other() -> None:
    text = "행복식당\n찰보리 2포\n늘 감사합니다"
    draft = check(
        text,
        {"first": 1, "last": 2, "kind": "other", **ME},
        {"lines": [item("찰보리")]},
        Known(customers=CUSTOMERS, products=PRODUCTS),
        RECEIVED,
    )
    assert draft.lines == []
    assert [(u.line, u.text) for u in loose_lines(text, [draft])] == [(3, "늘 감사합니다")]


_FIRST = "[김지어] [오전 9:00] 찰보리 2포"  # 이 줄만 건이 된다
_PAST = {**ME, "sender": at("김지어", 1)}


@pytest.mark.parametrize(
    ("rest", "want"),
    [
        # 빠진 건일 수 있다
        ("[박사장] [오전 9:10] 흑미 1박스", [2]),  # 다른 보낸 사람 표시
        ("바다분식은 흑미 1박스", [2]),  # 다른 거래처의 이름
        ("흑미 1박스 010-0000-1002", [2]),  # 전화
        ("바다집 흑미 1박스", [2]),  # 별명
        ("[박사장] [오전 9:10] 바다분식이에요 취소요\n수고하세요", [2]),
        # 아니다
        ("늘 수고하세요", []),
        ("[김지어] [오전 9:05] 고마워요", []),  # 같은 보낸 사람
        ("[행복식당] [오전 9:05] 고마워요", []),  # 같은 거래처의 다른 표시
        ("연락은 010-0000-1001 로 주세요", []),
        ("김지어 드림", []),
    ],
)
def test_missed_lines(rest: str, want: list[int]) -> None:
    text = f"{_FIRST}\n{rest}"
    known = Known(customers=CUSTOMERS, products=PRODUCTS, nicknames=(("바다집", "C2"),))
    case = {"first": 1, "last": 1, "kind": "order", **_PAST}
    draft = check(text, case, {"lines": [item("찰보리", line=1)]}, known, RECEIVED)
    assert [
        u.line for u in missed_lines(text, [draft_from_dict(draft_to_dict(draft))], known)
    ] == want


def test_another_shop_written_as_the_address() -> None:
    known = Known(customers=CUSTOMERS, products=PRODUCTS)
    case = {"first": 1, "last": 2, "kind": "order", **ME, "party": {"address": at("바다분식 앞")}}
    text = "행복식당\n찰보리 2포 바다분식 앞"
    draft = check(text, case, {"lines": [item("찰보리")]}, known, RECEIVED)
    assert missed_lines(text, [draft], known) == []
    # 배송지로 읽힌 가게가 따로 낸 주문은 나온 건의 거래처가 아니다
    more = f"{text}\n바다분식은 흑미 1박스"
    draft = check(more, case, {"lines": [item("찰보리")]}, known, RECEIVED)
    assert [u.line for u in missed_lines(more, [draft], known)] == [3]


def test_old_and_new_drafts_open() -> None:
    lines = [{"raw": "찰보리", "gone": 1}]
    old = {"original": "글", "lines": lines, "customer": {"code": "C1"}}
    opened = draft_from_dict(old)
    assert (opened.lines[0].raw, opened.lines[0].marks, opened.customer.code) == (
        "찰보리",
        {},
        "C1",
    )
    new = run(TABLE[0])
    assert draft_from_dict(draft_to_dict(new)) == new


# ── 한 건에 말한 사람·거래처가 둘(#453) ──

_GARAM = {"line": 1, "quote": "가람"}


def merged(name: str, text: str, *said: tuple[str, int], **case: Any) -> Any:
    """AI 가 여러 사람의 주문을 한 건으로 낸 답."""
    codes = {"찰보리": "P01", "보리쌀": "P01", "백미": "P05"}
    items = [item(word, codes[word], line=line) for word, line in said]
    return pytest.param(text, case, items, id=name)


@pytest.mark.parametrize(
    ("text", "case", "items"),
    [
        merged(
            "줄마다 다른 거래처 이름 — AI 는 첫 거래처만",
            "행복식당 찰보리 2포\n바다분식 백미 1포",
            ("찰보리", 1),
            ("백미", 2),
            customer=at("행복식당", 1),
        ),
        merged(
            "담당자 이름과 다른 상호",
            "김지어: 찰보리 2포\n바다분식: 백미 1포",
            ("찰보리", 1),
            ("백미", 2),
        ),
        merged(
            "번호가 둘",
            "010-0000-1001 찰보리 2포\n010-0000-1002 백미 1포",
            ("찰보리", 1),
            ("백미", 2),
        ),
        merged(
            "기준 자료에 없는 이름 — AI 는 보낸 사람 하나만",
            "[가람] 찰보리 2포\n[누리] 백미 1포",
            ("찰보리", 1),
            ("백미", 2),
            sender={**_GARAM, "value": "가람"},
        ),
        merged(
            "시각이 붙은 머리줄 — AI 는 보낸 사람 하나만",
            "9:12 가람 : 찰보리 2포\n9:15 누리 : 백미 1포",
            ("찰보리", 1),
            ("백미", 2),
            sender={**_GARAM, "value": "가람"},
        ),
        merged(
            "괄호에 든 거래처 인용 하나만",
            "<가람> 찰보리 2포\n<누리> 백미 1포",
            ("찰보리", 1),
            ("백미", 2),
            customer=_GARAM,
        ),
        merged(
            "AI 가 말한 사람을 하나만",
            "가람> 찰보리 2포\n누리> 백미 1포",
            ("찰보리", 1),
            ("백미", 2),
            speakers=[_GARAM],
        ),
        merged(
            "AI 가 말한 사람을 둘",
            "가람이에요 찰보리 2포\n누리예요 백미 1포",
            ("찰보리", 1),
            ("백미", 2),
            speakers=[_GARAM, at("누리", 2)],
        ),
    ],
)
def test_two_speakers_in_one_case_ask_customer_and_every_item(
    text: str, case: dict[str, Any], items: list[Any]
) -> None:
    draft = run(Row("", text, {}, items, case))
    assert (draft.customer.code, draft.customer.reason) == (None, MANY_SPEAKERS)
    assert "customer" in [x.name for x in draft.questions]
    assert [(x.code, x.item_cands) for x in draft.lines] == [(None, [i["code"]]) for i in items]
    assert all("code" in [a.name for a in x.questions] for x in draft.lines)


@pytest.mark.parametrize(
    ("text", "case", "items"),
    [
        merged(
            "한 사람이 여러 줄",
            "[가람] 안녕하세요\n[가람] 찰보리 2포\n[가람] 백미 1포",
            ("찰보리", 2),
            ("백미", 3),
            sender={**_GARAM, "value": "가람"},
            speakers=[_GARAM],
        ),
        merged(
            "한 거래처의 여러 줄 — 담당자 이름과 상호를 함께",
            "행복식당 김지어입니다\n찰보리 2포\n백미 1포\n행복식당으로 010-0000-1001",
            ("찰보리", 2),
            ("백미", 3),
            customer=at("행복식당", 1),
        ),
        merged(
            "배송지의 다른 상호",
            "행복식당\n찰보리 2포\n바다분식 앞으로 보내 주세요",
            ("찰보리", 2),
            customer=at("행복식당", 1),
            party={"address": at("바다분식 앞", 3)},
        ),
        merged(
            "가게의 대답",
            "[가람] 찰보리 2포\n[누리] 네 알겠습니다",
            ("찰보리", 1),
            sender={**_GARAM, "value": "가람"},
            speakers=[_GARAM, at("누리", 2)],
        ),
        merged(
            "품목: 수량 꼴의 목록",
            "가람: 주문이요\n찰보리: 2포\n백미: 1포",
            ("찰보리", 2),
            ("백미", 3),
            sender={**_GARAM, "value": "가람"},
        ),
    ],
)
def test_one_speaker_in_one_case_is_not_held(
    text: str, case: dict[str, Any], items: list[Any]
) -> None:
    draft = run(Row("", text, {}, items, case))
    assert draft.customer.reason != MANY_SPEAKERS
    assert [x.code for x in draft.lines] == [i["code"] for i in items]


def test_nickname_of_another_customer_holds_the_case() -> None:
    known = Known(customers=CUSTOMERS, products=PRODUCTS, nicknames=(("바닷가", "C2"),))
    case = {"first": 1, "last": 2, "kind": "order", **ME}
    draft = check("행복식당 찰보리 2포\n바닷가 백미 1포", case, {"lines": []}, known, RECEIVED)
    assert draft.customer.reason == MANY_SPEAKERS
    assert draft.customer.candidates == ["C1", "C2"]


# (글, 잡은 말과 12/18(금)에 맞는가) — 12/14(월)에 받은 글이다
_WORDS: list[tuple[str, list[tuple[str, bool]]]] = [
    ("금요일 (금) 목욜", [("금요일", True), ("(금)", True), ("목욜", False)]),
    (
        "오늘 내일 내일모레 글피",
        [("오늘", False), ("내일", False), ("내일모레", False), ("글피", False)],
    ),
    ("4일 뒤에, 사흘 후", [("4일 뒤", True), ("사흘 후", False)]),
    (
        "다음 주 담달 주말 이번 주말",
        [("다음 주", False), ("담달", False), ("주말", False), ("이번 주말", False)],
    ),
    ("12월에 보냄", [("12월", False)]),
    ("12월 18일, 12월 17일, 12월", [("12월 18일", True), ("12월 17일", False), ("12월", True)]),
    (
        "12/18 12.17 2026-12-18 ２０일",
        [("12/18", True), ("12.17", False), ("2026-12-18", True), ("２０일", False)],
    ),
    ("1/2박스 1.5L 010-0000-1218 3-12번지 2개월", []),
    ("입금일 우리 식당일 보낼게 낼게요 상담 주세요 다음 주문 일회용 2일분 10일 동안", []),
]


@pytest.mark.parametrize("text, want", _WORDS, ids=[w[0] for w in _WORDS])
def test_day_words(text: str, want: list[tuple[str, bool]]) -> None:
    found = amounts.day_words(text, date(2026, 12, 18), date(2026, 12, 14), ("박스",))
    assert [(text[s:e], ok) for s, e, ok in found] == want
