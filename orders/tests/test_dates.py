"""배송일 읽기(#338·#303). DB·네트워크 없음. 2026-12-12 는 토요일이다."""

from __future__ import annotations

import pytest

from orders import parser as P
from orders.tests.test_parser_quantity import PRICE_LISTS, VAGUE

TODAY = "2026-12-12"
REF = P.reference_from_dict(
    {
        "products": PRICE_LISTS["agri"],
        "vague": VAGUE,
        "customers": [{"code": "C001", "name": "박말순"}],
    }
)


def _draft(words: str, today: str = TODAY) -> P.Draft:
    return P.parse(REF, f"박말순 상토 10포 {words}", today=today)


def _date_miss(draft: P.Draft) -> list[str]:
    return [m["msg"] for m in P.validate(REF, draft) if m["msg"].startswith("배송일")]


def _lines(draft: P.Draft) -> list[tuple[object, ...]]:
    return [(line.code, line.qty) for line in draft.lines]


@pytest.mark.parametrize(
    ("words", "day", "today"),
    [
        ("12월 20일 배송", "2026-12-20", TODAY),
        ("20일", "2026-12-20", TODAY),
        ("20일까지", "2026-12-20", TODAY),
        ("20일에 부탁해요", "2026-12-20", TODAY),
        ("12/20 배송", "2026-12-20", TODAY),
        ("12. 20. 배송", "2026-12-20", TODAY),
        ("12.20(일)", "2026-12-20", TODAY),
        ("12월 12일", "2026-12-12", TODAY),  # 받은 날 포함
        ("12일", "2026-12-12", TODAY),
        ("10일", "2027-01-10", TODAY),
        ("3일 뒤", "2026-12-15", TODAY),
        ("이틀 뒤에요", "2026-12-14", TODAY),
        ("일주일 후", "2026-12-19", TODAY),
        ("내일 배송, 내일 오전이요", "2026-12-13", TODAY),
        ("내일(13일) 배송", "2026-12-13", TODAY),
        ("12월 18일 금요일", "2026-12-18", TODAY),
        ("18일(금)", "2026-12-18", TODAY),
        ("금요일 18일", "2026-12-18", TODAY),
        ("다음 주 금요일", "2026-12-18", "2026-12-09"),
        ("담주 금요일", "2026-12-18", "2026-12-09"),
        ("이번 주 금요일", "2026-12-11", "2026-12-09"),
        ("다음 달 5일", "2027-01-05", TODAY),
        ("열흘 뒤", "2026-12-22", TODAY),
        ("보름 후에요", "2026-12-27", TODAY),
        ("12월 25까지", "2026-12-25", TODAY),
        # 12월에서 1월로
        ("1월 3일", "2027-01-03", "2026-12-28"),
        ("3일", "2027-01-03", "2026-12-28"),
        # 31일이 없는 달 — 처음 오는 31일
        ("31일", "2026-12-31", "2026-11-15"),
        ("29일", "2027-03-29", "2027-01-30"),
        # 60일까지는 읽는다
        ("2월 10일", "2027-02-10", TODAY),
        # 돈 말의 날은 배송일이 아니고, 배송 말의 날은 읽는다
        ("내일 배송, 계산서는 31일자로", "2026-12-13", TODAY),
        ("계산서랑 같이 20일에 보내주세요", "2026-12-20", TODAY),
        ("입금했으니 20일 배송", "2026-12-20", TODAY),
    ],
)
def test_one_day_fills_the_delivery_date(words: str, day: str, today: str) -> None:
    draft = _draft(words, today)
    assert (draft.delivery_date, draft.date_flag, draft.asks) == (day, "", [])
    assert _lines(draft) == [("S1", 10)]  # 날짜의 수는 수량이 아니다


@pytest.mark.parametrize(
    ("words", "said", "today"),
    [
        ("12월 10일", "12월 10일", TODAY),  # 60일보다 멀다 — 지난 날짜를 적은 것
        ("3월 5일", "3월 5일", TODAY),
        ("2월 11일", "2월 11일", TODAY),  # 61일
        ("2월 30일", "2월 30일", TODAY),
        ("12월 32일", "12월 32일", TODAY),
        ("11월 31일", "11월 31일", "2026-11-15"),
        ("월말까지", "월말", TODAY),
        ("12월 초", "12월 초", TODAY),
        ("12월 중순에", "12월 중순", TODAY),
        ("12월 말까지", "12월 말", TODAY),
        ("매주 월요일", "매주 월요일", TODAY),
        ("주말 전에", "주말", TODAY),
        ("이번 주 안에", "이번 주", TODAY),
        ("다음 주에", "다음 주", TODAY),
        ("설 전에", "설 전", TODAY),
        ("3일 안에", "3일 안에", TODAY),
        ("며칠 뒤", "며칠 뒤", TODAY),
        ("20일 목요일", "20일 목요일", TODAY),  # 20일은 일요일이다
        ("이번 주 화요일", "이번 주 화요일", TODAY),  # 지난 요일
        ("일주일 안에", "일주일 안에", TODAY),
        ("한 달 뒤", "한 달 뒤", TODAY),
        ("12월 셋째 주", "12월 셋째 주", TODAY),
        ("1월에 보내주세요", "1월", TODAY),
        ("차주에", "차주", TODAY),
        ("이달 안에", "이달", TODAY),
        ("연휴 지나고", "연휴 지나고", TODAY),
        ("크리스마스 전에", "크리스마스 전", TODAY),
    ],
)
def test_a_day_it_cannot_read_is_asked_not_filled(words: str, said: str, today: str) -> None:
    draft = _draft(words, today)
    assert draft.delivery_date == ""
    assert draft.asks == [P.Ask("date", [said], [])]
    assert _date_miss(draft) == [f"배송일({said})"]  # 「배송일」이 따로 뜨지 않는다
    # 되풀이 말은 수량도 비운다(#345)
    assert _lines(draft) == [("S1", None if "매주" in words else 10)]


@pytest.mark.parametrize(
    ("words", "said", "days"),
    [
        ("내일 아니면 모레 오전", ["내일", "모레"], ["2026-12-13", "2026-12-14"]),
        ("내일, 모레 오전에 한 번 더", ["내일", "모레"], ["2026-12-13", "2026-12-14"]),
        ("20일 아니면 21일", ["20일", "21일"], ["2026-12-20", "2026-12-21"]),
        ("내일 또는 12월 초", ["내일", "12월 초"], ["2026-12-13"]),
        ("5일, 12일", ["5일", "12일"], ["2027-01-05", "2026-12-12"]),
        ("12월 20일까지, 27일까지", ["12월 20일", "27일"], ["2026-12-20", "2026-12-27"]),
    ],
)
def test_two_days_are_both_shown(words: str, said: list[str], days: list[str]) -> None:
    draft = _draft(words)
    assert draft.delivery_date == ""
    assert draft.asks == [P.Ask("date", said, days)]
    assert _date_miss(draft) == [f"배송일({'·'.join(said)})"]


def test_two_paragraphs_with_different_days_are_asked() -> None:
    draft = P.parse(REF, "박말순 상토 10포 내일\n\n박말순 고토 5포 모레 오전", today=TODAY)
    assert draft.asks == [P.Ask("date", ["내일", "모레"], ["2026-12-13", "2026-12-14"])]
    assert _lines(draft) == [("S1", 10), ("G1", 5)]


def test_picking_the_date_answers_it() -> None:
    draft = _draft("내일, 모레")
    draft.delivery_date = "2026-12-14"
    assert not _date_miss(draft)


@pytest.mark.parametrize(
    "words",
    [
        "",
        "입금은 20일에 할게요",
        "20일에 입금할게요",
        "계산서는 30일자로 끊어 주세요",
        "어제 받은 거 하나 더",
        "10일에 받은 거랑 같은 걸로",
        "12일에 주문한 거 확인",
        "지난주 금요일에 받은 것처럼",
        "즐거운 주말 되세요",
        "주말 잘 보내세요",
        "다음 주에 봬요",
        "오늘도 수고하세요",
        "3일 간격",
    ],
)
def test_words_that_are_not_a_delivery_day_leave_the_next_day(words: str) -> None:
    draft = P.parse(REF, f"박말순 상토 10포\n{words}", today=TODAY)
    assert (draft.delivery_date, draft.date_flag) == ("2026-12-13", P.DATE_GUESSED)
    assert draft.asks == []


def test_change_text_with_two_days_leaves_the_quantity_empty() -> None:
    draft = P.parse(REF, "박말순 상토 5일, 12일 10포로 변경", today=TODAY)
    assert (draft.kind, [line.qty for line in draft.lines]) == ("change", [None])


def test_turning_other_into_order_reads_the_days() -> None:
    draft = P.parse(REF, "박말순 내일이나 모레 갈게요", today=TODAY)
    draft.kind, draft.asks = "other", None
    draft.delivery_date = ""
    P.set_kind(REF, draft, "order", [])
    assert draft.asks == [P.Ask("date", ["내일", "모레"], ["2026-12-13", "2026-12-14"])]
    assert draft.delivery_date == ""


def test_the_day_said_is_not_copied_into_the_note() -> None:
    assert _draft("12/20 배송").note == ""
    assert _draft("20일 아니면 21일").note == "20일 아니면 21일"


# ── 적힌 날이 배송일이 아닌 글(#338 리뷰) ──────────────────────────────────────────────
@pytest.mark.parametrize(
    "words",
    [
        # 분수
        "1/2만 먼저 보내주세요",
        "2/3는 하우스로",
        "1/2은 하우스 1/2은 집",
        "1/3만 먼저",
        "반반 1/2씩 나눠서",
        "1/2 정도만",
        "1/2로 나눠 주세요",
        # 부정·쉼
        "20일은 안돼요",
        "20일엔 집에 없어요",
        "25일은 휴무예요",
        "월요일은 집에 없어요",
        "월요일은 쉬어요",
        "월요일은 휴무입니다",
        "내일은 비워요",
        "내일은 집에 없으니 문앞에 놔주세요",
        "일요일 빼고",
        "일요일 제외",
        "일요일 빼고 아무때나요",
        "20일은 배송 안 돼요",
        "20일에는 보내주지 마세요",
        "20일은 못 받아요",
        "20일은 자리 비웁니다",
        "20일은 쉬는 날",
        # 다른 일
        "15일에 파종해요",
        "토요일에 심을거에요",
        "20일에 쓸 거예요",
        "25일까지 서울 가요",
        "20일에 행사가 있어요",
        # 그 날이 아니라 그 앞뒤
        "20일 파종 예정이라 그전에 주세요",
        "20일에 심어요 그전에 부탁",
        "내일 비온대요. 그전에 주세요",
        "20일 전에 주세요",
        "20일전에 주세요",
        "20일 이전에",
        "20일 전까지",
        "20일 이후로 주세요",
        "20일 이후 아무때나",
        "20일 이후에 주세요",
        "내일 이후로",
        "20일 지나서 주세요",
    ],
)
def test_a_day_that_is_not_the_delivery_day_is_asked(words: str) -> None:
    draft = _draft(words)
    assert (draft.delivery_date, [a.kind for a in draft.asks or []]) == ("", ["date"])
    assert _lines(draft) == [("S1", 10)]


@pytest.mark.parametrize(
    ("words", "day"),
    [
        ("내일까지", "2026-12-13"),
        ("20일까지", "2026-12-20"),
        ("20일까지 꼭 부탁해요", "2026-12-20"),
        ("20일까지 차질 없이 부탁합니다", "2026-12-20"),
        ("20일 아무때나 상관없어요", "2026-12-20"),
        ("내일 사람 없으면 문 앞에 두세요", "2026-12-13"),
        ("내일 부재시 경비실에 맡겨주세요", "2026-12-13"),
        ("내일 배송, 전화 안 되면 문 앞에", "2026-12-13"),
        ("내일 보내주세요 창고 열쇠는 없습니다", "2026-12-13"),
        ("내일 도착 전에 전화 주세요", "2026-12-13"),
        ("내일 12시 전에 부탁해요", "2026-12-13"),
        ("1/5 배송", "2027-01-05"),
        ("1/5까지 보내주세요", "2027-01-05"),
        ("입금은 오늘 배송은 20일", "2026-12-20"),
        ("결제는 내일 배송은 20일", "2026-12-20"),
        ("오늘 주문합니다 20일에 보내주세요", "2026-12-20"),
    ],
)
def test_an_ordinary_deadline_is_still_read(words: str, day: str) -> None:
    draft = _draft(words)
    assert (draft.delivery_date, draft.asks) == (day, [])
    assert _lines(draft) == [("S1", 10)]


def test_a_day_mentioned_about_a_call_already_made_is_not_the_delivery_day() -> None:
    draft = _draft("오늘 전화드린 박말순입니다")
    assert (draft.date_flag, draft.asks) == (P.DATE_GUESSED, [])


@pytest.mark.parametrize(
    "words", ["5일 전에 시킨거랑", "5일전에 주문한거랑", "3일 전에 시켰던거랑"]
)
def test_a_day_of_an_earlier_order_is_not_the_delivery_day(words: str) -> None:
    draft = P.parse(REF, f"박말순 {words} 같은걸로 상토 10포", today=TODAY)
    assert (draft.date_flag, draft.asks) == (P.DATE_GUESSED, [])


@pytest.mark.parametrize(
    "words",
    [
        "내일 전화 주세요",
        "내일 전화드릴게요",
        "20일에 연락 주세요",
        "오늘 비가 오네요",
        "오늘 주문합니다",
    ],
)
def test_a_day_of_a_call_or_the_weather_is_not_the_delivery_day(words: str) -> None:
    draft = _draft(words)
    assert (draft.date_flag, draft.asks) == (P.DATE_GUESSED, [])
    assert _lines(draft) == [("S1", 10)]


def test_picking_up_today_is_today() -> None:
    assert _draft("오늘 가지러 갑니다").delivery_date == TODAY
