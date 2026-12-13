"""글 읽기에서 틀린 값이 확인되거나 헛막히는 꼴(#428 의 1·2·3·7·8)."""

from __future__ import annotations

import pytest

from orders import parser as P
from orders.tests.test_parser_quantity import PRICE_LISTS, VAGUE

TODAY = "2026-12-12"  # 토요일
CUSTOMERS = [{"code": "C001", "name": "박말순"}, {"code": "C002", "name": "행복농원"}]
AGRI, OFFICE = (
    P.reference_from_dict({"products": PRICE_LISTS[name], "vague": VAGUE, "customers": CUSTOMERS})
    for name in ("agri", "office")
)


def _draft(text: str, ref: P.Reference = AGRI) -> P.Draft:
    return P.parse(ref, text, sender="박말순", today=TODAY)


def _items(draft: P.Draft) -> list[str]:
    """확인을 막는 빈 품목 줄의 이름."""
    return [line.item for line in draft.lines if not line.code]


def _blocked(draft: P.Draft, ref: P.Reference = AGRI) -> list[str]:
    return [m["msg"] for m in P.validate(ref, draft, [])]


def _maybe(draft: P.Draft) -> list[str]:
    return [w for w in draft.warnings if w.startswith("품목일 수 있음")]


# ── 1. 줄을 바꿔 홀로 적은 모르는 품목 ────────────────────────────────────────────────────
WANTED = [
    ("- 호미", "호미"),
    ("· 호미", "호미"),
    ("• 지우개", "지우개"),
    ("- 장갑", "장갑"),
    ("장갑도", "장갑"),
    ("장갑도 주세요", "장갑"),
    ("장갑 하나", "장갑"),
    ("장갑 주세요", "장갑"),
    ("장갑 추가", "장갑"),
    ("장갑추가요", "장갑"),
    ("딱풀 주세요", "딱풀"),
    ("호미 부탁해요 주세요", "호미"),
]


@pytest.mark.parametrize(("row", "name"), WANTED, ids=[r for r, _ in WANTED])
def test_a_lone_row_that_asks_for_an_unknown_item_blocks(row: str, name: str) -> None:
    draft = _draft(f"상토 10포\n{row}\n고토 5포")
    assert [n for n in _items(draft) if name in n]
    assert not _maybe(draft)


@pytest.mark.parametrize("name", ["장갑", "호미", "지우개", "딱풀", "모종삽", "전정가위"])
def test_a_lone_unknown_name_is_told_on_the_card_without_blocking(name: str) -> None:
    draft = _draft(f"상토 10포\n{name}\n고토 5포")
    assert not _blocked(draft)
    assert _maybe(draft) == [f"품목일 수 있음: {name}"]


def test_lone_names_are_told_in_one_notice() -> None:
    assert _maybe(_draft("상토 10포\n장갑\n호미\n장갑")) == ["품목일 수 있음: 장갑, 호미"]


@pytest.mark.parametrize(
    "row",
    [
        "박말순",
        "박말순 드림",
        "- 박말순",
        "행복농원",
        "행복농원입니다",
        "김민수",
        "김과장",
        "안녕하세요",
        "감사합니다",
        "수고하세요",
        "좋은 하루 되세요",
        "3층 사무실",
        "현관",
        "현관 부탁드려요",
        "문 앞에 놔주세요",
        "내일",
        "12/20 배송",
        "010-1234-5678",
        "배송 부탁드립니다",
        "빨리 부탁해요",
        "계산서 발행 부탁드려요",
        "착불입니다",
        "주문합니다",
        "추가 주문요",
        "잘 부탁드립니다",
    ],
)
def test_a_lone_row_that_is_not_an_item_is_silent(row: str) -> None:
    draft = _draft(f"상토 10포\n{row}")
    assert not _items(draft)
    assert not _maybe(draft)


# ── 2. 내일모래 ───────────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize(
    "said",
    [
        "내일모래 보내주세요",
        "낼모래 보내주세요",
        "낼모래",
        "내일모래까지",
        "내일모 보내주세요",
        "오늘내일 중",
    ],
)
def test_a_misspelled_day_is_asked_and_makes_no_item(said: str) -> None:
    draft = _draft(f"상토 10포 {said}")
    assert draft.date_ask and not draft.delivery_date
    assert not _items(draft)


@pytest.mark.parametrize(
    ("said", "day"),
    [
        ("내일모레", "2026-12-14"),
        ("내일 모래 보내주세요", None),  # 띄어 쓴 「모래」는 품목일 수 있다
        ("내일까지", "2026-12-13"),
        ("내일은 꼭", "2026-12-13"),
        ("내일배송", "2026-12-13"),
        ("내일오전에", "2026-12-13"),
        ("내일아침 일찍", "2026-12-13"),
        ("내일중으로", "2026-12-13"),
        ("내일보내주세요", "2026-12-13"),
        ("내일갖다주세요", "2026-12-13"),
        ("내일꼭 부탁해요", "2026-12-13"),
        ("내일이요", "2026-12-13"),
        ("내일입니다", "2026-12-13"),
        ("내일쯤", "2026-12-13"),
        ("오늘중", "2026-12-12"),
        ("모레까지", "2026-12-14"),
        ("모레부터", "2026-12-14"),
    ],
)
def test_a_day_word_with_its_usual_tail_is_read(said: str, day: str | None) -> None:
    draft = _draft(f"상토 10포 {said}")
    if day is None:
        assert draft.delivery_date == "2026-12-13"
    else:
        assert draft.delivery_date == day and not draft.date_ask


# ── 3. 부서 둘 ────────────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize(
    "text",
    [
        "복사지 3박스 총무부, 영업부",
        "복사지 3박스 총무과 영업과",
        "복사지3박스 총무과,영업과",
        "총무부랑 영업부 복사지 3박스",
        "복사지 3박스 총무부와 영업부",
        "볼펜 10EA 인사부, 경리부",
        "복사지 3박스 총무부, 영업팀",
    ],
)
def test_two_departments_are_asked(text: str) -> None:
    draft = _draft(text, OFFICE)
    assert draft.places_ask and len(draft.places_ask.words) == 2


@pytest.mark.parametrize(
    "text",
    [
        "복사지 3박스 총무부",
        "복사지 3박스 영업과 앞으로",
        "복사지 3박스 총무과에 보내주세요",
        "복사지 3박스 총무부 김대리",
        "복사지 3박스 총무부 3층",
        "영업부 김부장입니다. 복사지 3박스 총무과로 보내주세요",
        "구매부 박말순입니다\n복사지 3박스 총무과",
    ],
)
def test_one_department_is_not_asked(text: str) -> None:
    assert not _draft(text, OFFICE).places_ask


# ── 7. 곳 ─────────────────────────────────────────────────────────────────────────────────
def _each(text: str) -> list[P.Number]:
    draft = _draft(text)
    assert draft.places_ask
    draft.places_ask.answer = "each"
    return [P.ordered_qty(draft, line) for line in draft.lines]


@pytest.mark.parametrize(
    ("text", "totals"),
    [
        ("상토 10포 고토 5포 2층, 3층", [20, 10]),
        ("2층, 3층 상토 10포, 고토 5포", [20, 10]),
        ("상토 10포 2층, 3층, 고토 5포", [20, 10]),
        ("상토10포 고토5포 2층,3층", [20, 10]),
        ("상토 10포랑 고토 5포 2층이랑 3층", [20, 10]),
        ("상토 10포 2층, 3층\n고토 5포 4층", [20, 5]),
        ("상토 10포 2층, 3층 / 고토 5포 4층", [20, 5]),
        ("상토 10포 2층, 3층, 고토 5포 4층", [20, 5]),
    ],
)
def test_places_of_unknown_owner_multiply_every_line(text: str, totals: list[int]) -> None:
    assert _each(text) == totals


# 곳을 품목 앞에 적은 줄
@pytest.mark.parametrize(
    ("text", "totals"),
    [
        ("2층, 3층 상토 10포, 4층 고토 5포", [20, 5]),
        ("2층 3층 상토 10포 4층 고토 5포", [20, 5]),
        ("본관, 별관 상토 10포, 창고 고토 5포", [20, 5]),
        ("2층 상토 10포, 3층, 4층 고토 5포", [10, 10]),
        # 앞 문장의 곳은 품목 앞에 적은 곳이 아니다
        ("1층 사무실입니다. 상토 10포 2층, 3층, 고토 5포", [30, 15]),
    ],
)
def test_places_written_before_each_item_belong_to_it(text: str, totals: list[int]) -> None:
    assert _each(text) == totals


@pytest.mark.parametrize(
    "text",
    [
        "2층, 3층 상토 10포, 4층 고토 5포 5층",
        "본관 상토 10포, 고토 5포 2층, 3층",
    ],
)
def test_places_at_both_ends_of_a_row_leave_the_quantities_empty(text: str) -> None:
    draft = _draft(text)
    assert [line.qty for line in draft.lines] == [None, None]
    assert any(m["field"] == "line0.qty" for m in P.validate(AGRI, draft, []))


@pytest.mark.parametrize(
    "text",
    [
        "상토 10포 3층 엘리베이터 앞, 부재시 경비실",
        "상토 10포 3층 부재 시에는 1층 경비실",
        "상토 10포 3층, 부재중이면 경비실",
        "상토 10포 3층. 사람 없으면 경비실",
        "상토 10포 3층, 안 계시면 관리실",
        "상토 10포 3층, 못 받으면 경비실",
    ],
)
def test_the_fallback_place_is_not_a_second_place(text: str) -> None:
    draft = _draft(text)
    assert not draft.places_ask
    assert [line.qty for line in draft.lines] == [10]


@pytest.mark.parametrize(
    ("text", "count"),
    [
        ("상토 10포 3층 엘리베이터 앞, 나머지는 경비실", 2),
        ("상토 10포 경비실, 관리실", 2),
        ("상토 10포 2층, 3층 부재시 경비실", 2),
    ],
)
def test_places_that_are_not_a_fallback_are_still_asked(text: str, count: int) -> None:
    draft = _draft(text)
    assert draft.places_ask and len(draft.places_ask.words) == count


# ── 8. 품목이 아닌 말 ─────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize(
    "said",
    [
        " 보내주셰요",
        " 갔다주세요",
        " 트럭 못들어와요",
        " 새걸로",
        "\n새걸로",
        "\n오늘 통화한 대로",
        " 말한대로",
        "\n갔다주세요",
        " 가져다 주새요",
    ],
)
def test_words_shaped_unlike_an_item_name_do_not_block(said: str) -> None:
    draft = _draft(f"상토 10포{said}")
    assert not _items(draft)
    assert not _maybe(draft)


@pytest.mark.parametrize(
    ("said", "name"),
    [
        (" 장갑", "장갑"),
        (" 장갑 새걸로", "장갑"),
        (" 호미 큰걸로", "호미"),
        (" 장갑 보내주셰요", "장갑"),
        (" 지우개 갔다주세요", "지우개"),
        (" 딱풀 통화한 대로", "딱풀"),
        (" 못뽑이", "못뽑이"),
        (" 호미 가져와요", "호미"),
    ],
)
def test_an_unknown_item_next_to_such_words_still_blocks(said: str, name: str) -> None:
    assert [n for n in _items(_draft(f"상토 10포{said}")) if name in n]


# 「좀·필요·부탁」만 붙은 줄은 맺음말과 꼴이 같아 막지 않고 알리기만 한다
@pytest.mark.parametrize(
    ("row", "name"),
    [
        ("장갑 부탁드려요", "장갑"),
        ("답장 부탁드려요", "답장"),
        ("지게차 필요해요", "지게차"),
        ("잔돈 좀", "잔돈"),
        ("장갑 좀", "장갑"),
        ("호미 필요해요", "호미"),
        ("협조 부탁드립니다", "협조"),
    ],
)
def test_a_lone_row_with_only_a_soft_ask_is_told_without_blocking(row: str, name: str) -> None:
    draft = _draft(f"상토 10포\n{row}")
    assert not _blocked(draft)
    [notice] = _maybe(draft)
    assert name in notice


@pytest.mark.parametrize("said", ["내일상차", "내일하차", "내일수령", "내일 인수", "내일출고"])
def test_a_day_word_joined_to_a_delivery_word_is_read(said: str) -> None:
    assert _draft(f"상토 10포 {said}").delivery_date == "2026-12-13"


@pytest.mark.parametrize(
    "place",
    ["총무부 창고", "생산부 사무실", "영업부 앞 창고", "영업부 옆 사무실", "3층 총무과 사무실"],
)
def test_a_department_before_its_room_is_one_place(place: str) -> None:
    assert _draft(f"복사지 3박스 {place}", OFFICE).places_ask is None


@pytest.mark.parametrize("name", ["포도", "삽도"])
def test_a_two_letter_name_ending_in_do_is_not_read_as_a_particle(name: str) -> None:
    assert not _blocked(_draft(f"상토 10포\n{name}"))


# 곳 낱말만 되풀이한 긴 글 — 시험 CPU 한도(1초)가 곳 견주기의 시간을 지킨다
@pytest.mark.parametrize("unit", ["3층 로비, ", "3층 회의실에 두고 4층 로비, "])
def test_a_long_run_of_places_is_read_in_time(unit: str) -> None:
    assert P.places(AGRI, (unit * 500)[:3000])


@pytest.mark.parametrize(
    "text",
    [
        "품명 수량\n상토 10포",
        "품목 / 수량\n상토 10포",
        "NO 품명 수량\n상토 10포",
        "상토 10포\n받는사람 편옥자",
    ],
)
def test_a_header_row_or_a_recipient_label_is_not_told_as_an_item(text: str) -> None:
    draft = _draft(text)
    assert not [w for w in draft.warnings if w.startswith(P.MAYBE_ITEM)]


# ── 리뷰 A. 부서와 층·방은 한 곳이다. 부서끼리 둘일 때만 묻는다 ───────────────────────────
@pytest.mark.parametrize(
    "text",
    [
        "총무부 복사지 3박스 3층 회의실로 보내주세요",
        "총무부\n복사지 3박스\n3층 회의실",
        "총무과 홍길동\n복사지 3박스 3층 회의실",
        "푸른상사 총무과\n복사지 3박스\n본관 2층",
        "복사지 3박스 총무부로, 계산서는 경리부로",
        "복사지 3박스 총무부 옆 회의실",
        "복사지 3박스 총무부\n2층 회의실로 보내주세요",
        "복사지 3박스 총무부, 창고",
        "총무부 3층 복사지 3박스, 3층 회의실로 보내주세요",
        "복사지 3박스 3층 총무부\n3층 회의실",
    ],
)
def test_a_department_with_a_floor_or_room_is_one_place(text: str) -> None:
    draft = _draft(text, OFFICE)
    assert not draft.places_ask
    assert [line.qty for line in draft.lines] == [3]


@pytest.mark.parametrize(
    "text",
    [
        "복사지 3박스 총무부 2층, 영업부 3층",
        "복사지 3박스 총무부, 영업부 창고",
        "총무부 복사지 3박스, 영업부 3층 회의실",
        "복사지 3박스 2층, 3층 회의실",
        "영업팀 복사지 3박스 3층 회의실",
    ],
)
def test_two_departments_or_two_rooms_are_still_asked(text: str) -> None:
    assert _draft(text, OFFICE).places_ask


# ── 리뷰 B. 맡길 곳 하나만 빼고 뒤의 진짜 곳은 센다 ──────────────────────────────────────
@pytest.mark.parametrize(
    "text",
    [
        "상토 10포 2층 부재시 경비실, 3층",
        "상토 10포 2층 부재시 경비실\n3층 부재시 관리실",
        "상토 10포 2층(부재시 경비실), 3층(부재시 관리실)",
        "상토 10포 2층 부재시 경비실, 그리고 3층 사무실",
    ],
)
def test_places_after_a_fallback_place_are_counted(text: str) -> None:
    draft = _draft(text)
    assert draft.places_ask and len(draft.places_ask.words) == 2


# ── 리뷰 C. 다른 글 줄의 곳은 곱하지 않는다 ──────────────────────────────────────────────
@pytest.mark.parametrize(
    ("text", "totals"),
    [
        ("상토 10포, 고토 5포 2층, 3층\n퇴비 3포 4층", [20, 10, 3]),
        ("2층, 3층 상토 10포, 고토 5포\n퇴비 3포", [20, 10, 3]),
        ("상토 10포, 고토 5포 2층, 3층\n퇴비 3포", [20, 10, 3]),
        # 곳을 적은 품목이 둘이면 곳 없는 품목의 수량을 비운다(0)
        ("상토 10포 2층, 3층, 고토 5포 4층, 퇴비 3포", [20, 5, 0]),
    ],
)
def test_places_of_one_row_do_not_multiply_another(text: str, totals: list[int]) -> None:
    assert _each(text) == totals


# ── 리뷰 D. 라벨·머리 줄은 품목이 아니다 ─────────────────────────────────────────────────
@pytest.mark.parametrize(
    "row",
    [
        "- 배송일: 내일",
        "- 납품일/희망일/도착일: 내일",
        "* 납기: 내일",
        "- 배송지: 푸른시 푸른로 12",
        "- 주문내역",
        "납기: 내일",
        "납품일 12/15",
        "배송지: 푸른시 푸른로 12",
        "발주서",
        "방문수령",
    ],
)
def test_a_label_row_neither_blocks_nor_is_told(row: str) -> None:
    for text in (f"- 상토 10포\n{row}", f"{row}\n- 상토 10포"):
        draft = _draft(text)
        assert not _items(draft)
        assert not _maybe(draft)


@pytest.mark.parametrize("row", ["- 호미", "- 메모지", "- 택배박스", "- 발주서 주세요"])
def test_a_bulleted_unknown_item_still_blocks(row: str) -> None:
    assert _items(_draft(f"상토 10포\n{row}"))


# ── 리뷰 E. 홀로 선 모르는 품목은 알리거나 막는다 ────────────────────────────────────────
@pytest.mark.parametrize("row", ["장갑 필요", "장갑 부탁이요", "장갑 주문이요"])
def test_a_bare_soft_ask_is_told(row: str) -> None:
    draft = _draft(f"상토 10포\n{row}")
    assert not _blocked(draft)
    assert _maybe(draft) == ["품목일 수 있음: 장갑"]


@pytest.mark.parametrize(
    ("row", "name"),
    [
        ("아 장갑도 주세요", "장갑"),
        ("장갑도 다 주세요", "장갑"),
        ("장갑도 저번처럼 주세요", "장갑"),
        ("할머니 장갑도 주세요", "장갑"),
        ("사무실 커피도 주세요", "커피"),
        ("양동이 주세요", "양동이"),
        ("- 양동이", "양동이"),
        ("장갑도요", "장갑"),
        ("장갑 하나요", "장갑"),
    ],
)
def test_a_lone_request_with_other_words_blocks(row: str, name: str) -> None:
    draft = _draft(f"상토 10포\n{row}")
    assert [n for n in _items(draft) if name in n]


@pytest.mark.parametrize(
    "row",
    [
        "마당에 내려놔 주세요",
        "내일도 보내주세요",
        "영수증도 같이 주세요",
        "전화도 주세요",
        "세금계산서 필요",
        "배송 부탁이요",
    ],
)
def test_a_request_that_names_no_item_stays_silent(row: str) -> None:
    draft = _draft(f"상토 10포\n{row}")
    assert not _items(draft)
    assert not _maybe(draft)


# ── 리뷰 F. 붙여 쓴 품목 이름은 「걸로」에 쓸려 가지 않는다 ────────────────────────────────
@pytest.mark.parametrize(
    "said",
    ["호미큰걸로", "장갑새걸로", "호미큰거로", "보내주셰요 장갑"],
)
def test_an_item_glued_to_an_aside_still_blocks(said: str) -> None:
    assert _items(_draft(f"상토 10포 {said}"))


@pytest.mark.parametrize(
    "said",
    ["새걸로", "큰걸로", "좋은걸로", "튼튼한거로", "저번걸로", "빨간걸로", "그걸로", "보내주셰요"],
)
def test_an_aside_alone_is_still_free(said: str) -> None:
    assert not _items(_draft(f"상토 10포 {said}"))


# ── 리뷰 G. 날을 바꾸지 않는 말이 붙은 날은 읽는다 ───────────────────────────────────────
@pytest.mark.parametrize(
    "said",
    [
        "내일와주세요",
        "내일오세요",
        "내일발송",
        "내일발송 부탁드려요",
        "내일방문",
        "내일택배",
        "내일택배로",
        "내일바로",
        "내일빨리",
        "내일정도",
    ],
)
def test_a_day_word_with_a_known_tail_keeps_its_day(said: str) -> None:
    draft = _draft(f"상토 10포 {said}")
    assert draft.delivery_date == "2026-12-13" and not draft.date_ask


@pytest.mark.parametrize("said", ["내일상토", "내일박말순", "내일모래와주세요", "내일다음날에요"])
def test_a_day_word_with_an_unknown_tail_is_asked(said: str) -> None:
    draft = _draft(f"상토 10포 {said}")
    assert draft.date_ask and not draft.delivery_date
