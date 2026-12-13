"""새로 막히는 주문 줄과 말없이 지나가는 읽기(#431). 예문의 이름은 가상이다."""

from __future__ import annotations

import pytest

from orders import parser as P
from orders.tests.test_parser_quantity import PRICE_LISTS, VAGUE
from orders.tests.test_reading_428 import AGRI, OFFICE, _blocked, _draft, _items, _maybe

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


# 이름표 줄은 막지 않는다 — 값이 날짜뿐이면 이름표가 품목일 수 있어 알린다(이슈 2)
@pytest.mark.parametrize(
    "row",
    [
        "- 장갑: 내일",
        "장갑: 내일",
        "* 호미: 모레",
        # 배송 말 표에도 맞는 꼴에도 없는 이름표는 「장갑: 내일」과 같다
        "날짜: 내일",
        "일정: 모레",
        "기한: 내일",
        "시간: 내일 오전",
        "희망: 모레",
    ],
)
def test_a_labelled_thing_with_only_a_date_is_told(row: str) -> None:
    draft = _draft(f"상토 10포\n{row}")
    assert not _blocked(draft)
    assert _maybe(draft)


@pytest.mark.parametrize(
    "row",
    [
        "- 배송일: 내일",
        "- 희망일: 내일",
        "- 받는날: 모레",
        "- 수령일: 12/15",
        "납기: 내일",
        "- 납기: 내일",
        "* 납기: 내일",
    ],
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


# ── 2. 말없이 지나가지 않는다 ────────────────────────────────────────────────────────────
@pytest.mark.parametrize(
    "text",
    [
        "상토 10포 호미작은걸로",
        "상토 10포 호미 작은걸로",
        "상토 10포\n호미작은걸로",
        "상토 10포 호미큰걸로",
        "상토 10포\n낫새걸로",
    ],
)
def test_a_thing_glued_to_a_modifier_is_blocked_or_told(text: str) -> None:
    draft = _draft(text)
    said = "낫" if "낫" in text else "호미"
    assert [n for n in _items(draft) + _maybe(draft) if said in n]


@pytest.mark.parametrize(
    "text", ["상토 10포 작은걸로", "상토 10포 새걸로 주세요", "상토 10포 파란걸로"]
)
def test_a_modifier_alone_is_quiet(text: str) -> None:
    draft = _draft(text)
    assert not _items(draft)
    assert not _maybe(draft)


@pytest.mark.parametrize(
    "text",
    [
        "상토 10포 말고 고토 5포\n장갑도 주세요",
        "상토 10포 취소해 주세요\n장갑도 주세요",
        "상토 10포 말고 고토 5포\n- 호미",
    ],
)
def test_turning_a_change_into_an_order_tells_the_thing_that_has_no_line(text: str) -> None:
    draft = _draft(text)
    assert draft.kind != "order"
    P.set_kind(AGRI, draft, "order", [])
    said = "호미" if "호미" in text else "장갑"
    assert [n for n in _items(draft) + _maybe(draft) if said in n and "\n" not in n]


# ── 4. 품목이 아닌 말 ────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize(
    "text",
    [
        "총무과 복사지 3박스, 영업과 볼펜 10EA",
        "총무과랑 복사지 3박스, 영업과는 볼펜 10EA",
        "총무부 복사지 3박스, 경리부 볼펜 10EA",
    ],
)
def test_a_department_before_an_item_is_not_an_item(text: str) -> None:
    assert not _items(_draft(text, OFFICE))


@pytest.mark.parametrize(
    "tail",
    [
        "오늘꺼",
        "내일점심때",
        "모레즈음",
        "내일꺼요",
        "오늘거",
        "내일 점심때",
        "모레쯤",
        "내일아침때",
        "오늘껀",
        "모레즈음에",
    ],
)
def test_what_is_left_of_a_date_word_is_not_an_item(tail: str) -> None:
    for text in (f"상토 10포 {tail}", f"상토 10포 {tail} 보내주세요"):
        draft = _draft(text)
        assert not _items(draft)
        assert not _maybe(draft)


@pytest.mark.parametrize("tail", ["내일장갑", "내일거름", "내일주머니", "오늘호미"])
def test_a_thing_glued_to_a_date_word_is_not_lost(tail: str) -> None:
    draft = _draft(f"상토 10포\n{tail} 주세요")
    assert [n for n in _items(draft) + _maybe(draft) if tail[2:] in n]


@pytest.mark.parametrize("text", ["상토 10포\n담요", "상토 10포 담요", "상토 10포\n담요 주세요"])
def test_the_name_keeps_its_last_syllable(text: str) -> None:
    said = " ".join(_items(_draft(text)) + _maybe(_draft(text)))
    assert "담요" in said


@pytest.mark.parametrize("row", ["- 107동이", "107동이요", "- 1203동", "상토 10포 107동이"])
def test_a_building_number_is_not_a_quantity(row: str) -> None:
    draft = _draft(f"상토 10포\n{row}" if "상토" not in row else row)
    assert [(line.code, line.qty) for line in draft.lines] == [("S1", 10)]


@pytest.mark.parametrize(
    "row",
    [
        "영수증 필요없습니다",
        "영수증은 필요 없어요",
        "계산서 따로 필요없어요",
        "명세서는 안 필요없어요",
    ],
)
def test_no_receipt_needed_is_not_a_cancel(row: str) -> None:
    for text in (f"상토 10포\n{row}", f"상토 10포 {row}"):
        assert _draft(text).kind == "order"


@pytest.mark.parametrize(
    "text",
    [
        "상토 10포 필요없어요",
        "전부 필요없습니다",
        "영수증 말고 상토 필요없어요",
        "상토 10포 취소, 영수증 필요없어요",
    ],
)
def test_no_item_needed_is_still_a_cancel(text: str) -> None:
    assert _draft(text).kind in ("cancel", "change")


CORN = P.reference_from_dict(
    {
        "products": [*PRICE_LISTS["agri"], {"code": "K1", "name": "옥수수", "unit": "포"}],
        "vague": VAGUE,
        "customers": [
            {"code": "C001", "name": "박말순"},
            {"code": "C003", "name": "가람들 옥수수작목반"},
        ],
    }
)


@pytest.mark.parametrize(
    "text",
    [
        "가람들 옥수수작목반\n상토 10포",
        "가람들 옥수수작목반 상토 10포",
        "가람들 옥수수작목반입니다\n상토 10포",
        "상토 10포\n가람들 옥수수작목반",
    ],
)
def test_an_item_word_inside_a_customer_name_is_not_a_line(text: str) -> None:
    draft = _draft(text, CORN)
    assert [line.code for line in draft.lines] == ["S1"]


def test_a_customer_name_adds_no_candidate_to_a_change() -> None:
    draft = _draft("가람들 옥수수작목반\n상토 10포 말고 5포", CORN)
    assert [(line.code, line.item_cands) for line in draft.lines] == [("S1", [])]


@pytest.mark.parametrize("text", ["옥수수 10포", "가람들 옥수수작목반 옥수수 10포"])
def test_the_item_itself_is_still_read(text: str) -> None:
    assert [line.code for line in _draft(text, CORN).lines] == ["K1"]


# ── 5. 「내일모래」 ──────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("said", ["내일모래 보내주세요", "낼모래까지요", "내일모래쯤 갖다 주세요"])
def test_a_two_day_word_leaves_no_day_in_the_note(said: str) -> None:
    draft = _draft(f"상토 10포 {said}")
    assert not [word for word in ("내일", "낼", "모래") if word in draft.note]
    assert said in draft.original


# ── 3. 곳 ────────────────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize(
    ("text", "count"),
    [
        ("상토 10포 2층 부재중이면 관리실이나 경비실", 1),
        ("상토 10포 2층 부재시 경비실 또는 관리실", 1),
        ("상토 10포 3층, 없으면 경비실", 1),
        ("상토 10포 3층. 안 계시면 옆 매장이나 경비실", 1),
        ("상토 10포 2층 전화 안받으면 경비실", 1),
        ("상토 10포 2층 전화 안 받으면 관리실", 1),
        ("상토 10포\n- 납품장소: 본관 1층", 1),
        ("상토 10포\n배송 장소 : 본관 1층", 1),
        ("상토 10포\n- 도착지: 별관 2층", 1),
        # 진짜 둘째 곳은 계속 센다
        ("상토 10포 2층이랑 3층 경비실", 2),
        ("상토 10포 2층 사무실, 3층 관리실", 2),
        ("상토 10포 2층, 3층 부재시 경비실", 2),
        ("상토 10포\n- 납품장소: 본관 1층, 별관 2층", 2),
    ],
)
def test_places_are_counted_as_written(text: str, count: int) -> None:
    assert len(P.places(AGRI, text)) == count


def test_a_place_to_leave_it_is_not_counted() -> None:
    assert len(P.places(AGRI, "상토 10포 전화 안받으면 경비실")) <= 1


@pytest.mark.parametrize(
    ("text", "count"),
    [
        ("영업팀 복사지 3박스 3층 회의실", 1),
        ("영업팀 창고 복사지 3박스", 1),
        ("복사지 3박스 영업팀 창고", 1),
        ("영업팀 복사지 3박스 창고", 1),
        ("영업팀, 창고 복사지 3박스", 2),
        ("생산팀, 영업팀 복사지 3박스", 2),
        ("복사지 3박스 영업팀이랑 회의실", 2),
    ],
)
def test_a_team_before_its_room_is_one_place(text: str, count: int) -> None:
    assert len(P.places(OFFICE, text)) == count


# ── 5. 줄마다 다른 곳, 뺀 줄 ─────────────────────────────────────────────────────────────
def _notes(text: str) -> list[str]:
    draft = _draft(text)
    for ask in draft.asks or ():
        ask.answer = ask.options[0]
    return [row.note for row in P.confirm(AGRI, draft, P.State(ledger=[])).added]


@pytest.mark.parametrize(
    ("text", "wheres"),
    [
        ("2층, 3층 상토 10포, 4층 고토 5포", ["2층·3층", "4층"]),
        ("2층 상토 10포, 4층 고토 5포", ["2층", "4층"]),
        ("상토 10포 2층\n고토 5포 3층", ["2층", "3층"]),
    ],
)
def test_each_row_says_where_it_goes(text: str, wheres: list[str]) -> None:
    notes = _notes(text)
    said = f"상토 {wheres[0]} / 고토 {wheres[1]}"
    assert _draft(text).note.startswith(said)
    # 카드의 비고 그대로가 배차표에 간다 — 뒤에 따로 붙이지 않는다
    assert notes == [_draft(text).note] * 2


@pytest.mark.parametrize("text", ["2층 상토 10포, 고토 5포", "상토 10포 2층\n고토 5포 2층"])
def test_one_shared_place_is_not_repeated(text: str) -> None:
    assert "상토 2층" not in _draft(text).note


def _without(text: str, code: str) -> str:
    draft = _draft(text)
    dropped = [line for line in draft.lines if line.code == code]
    draft.lines = [line for line in draft.lines if line.code != code]
    P.keep_dropped(draft, dropped, AGRI)
    return draft.note


def test_words_between_a_dropped_and_a_kept_item_stand_apart() -> None:
    note = _without("상토 10포 편옥자네 고토 3포", "S1")
    assert note.endswith("편옥자네 / 뺀 줄: 상토 10포")
    assert "고토" not in note


# ── PR 433 리뷰 ──────────────────────────────────────────────────────────────────────────
# 1. 팀이 낀 진짜 둘째 곳
@pytest.mark.parametrize(
    "text",
    [
        "상토 10포씩 디자인팀 마케팅팀",
        "상토 10포 영업팀 생산팀",
        "영업팀 상토 10포씩 창고도",
        "영업팀 상토 10포 3층 회의실도",
        "영업팀 상토 10포 그리고 창고",
        "영업팀 상토 10포\n3층 회의실에도 같이",
        "상토 10포 3층 회의실 영업팀도",
    ],
)
def test_a_team_beside_a_second_place_asks(text: str) -> None:
    draft = _draft(text)
    assert [a for a in draft.asks or () if a.kind == "places"]
    assert _blocked(draft)


# 2. 곳 이름표가 아닌 배송 이름표의 값은 품목일 수 있다
@pytest.mark.parametrize(
    "row",
    ["- 납품내역: 장갑", "배송내역: 장갑", "- 배송물건: 장갑", "납품내역: 장갑"],
)
def test_a_thing_under_a_delivery_label_is_blocked_or_told(row: str) -> None:
    draft = _draft(f"상토 10포\n{row}")
    assert [n for n in _items(draft) + _maybe(draft) if "장갑" in n]


@pytest.mark.parametrize(
    "row", ["- 배송지: 푸른빌라", "납품처: 푸른상사", "- 도착지: 큰나무 옆", "배송 장소: 본관"]
)
def test_a_place_label_is_quiet(row: str) -> None:
    draft = _draft(f"상토 10포\n{row}")
    assert not _items(draft)
    assert not _maybe(draft)


# 3. 배송일로 쓴 「내일모래」만 비고에서 뺀다
@pytest.mark.parametrize(
    ("text", "note"),
    [
        ("상토 10포\n입금은 내일모래까지 하겠습니다", "입금은 내일모래까지 하겠습니다"),
        ("상토 10포 12/15 배송, 잔금은 내일모래", "배송, 잔금은 내일모래"),
        ("상토 10포 모레 보내주세요\n내일모래 비온대요", "모레 / 내일모래 비온대요"),
        ("상토 10포 내일 보내주세요\n내일모래는 문 닫아요", "내일 / 내일모래는 문 닫아요"),
        ("상토 10포 내일모래 보내주세요", ""),
        ("상토 10포\n내일모래까지 부탁해요", "까지 부탁해요"),
    ],
)
def test_only_the_asked_two_day_word_leaves_the_note(text: str, note: str) -> None:
    got = _draft(text).note
    if note.startswith("까지"):
        assert "모래" not in got
    else:
        assert got == note


# 5. 곳 요약은 카드의 비고에 있고, 직원이 고친 글만 나간다
def test_an_edited_note_is_the_only_note_on_the_board() -> None:
    draft = _draft("상토 10포 2층\n고토 5포 3층")
    assert draft.note == "상토 2층 / 고토 3층"
    draft.note = "둘 다 1층으로 변경"
    added = P.confirm(AGRI, draft, P.State(ledger=[])).added
    assert [row.note for row in added] == ["둘 다 1층으로 변경"] * 2


def test_the_same_item_to_two_places_says_how_many_go_where() -> None:
    assert _draft("상토 10포 2층\n상토 5포 3층").note == "상토 10포 2층 / 상토 5포 3층"


def test_a_floor_no_item_owns_stays_in_the_note() -> None:
    assert "1층은 잠겨 있어요" in _draft("상토 10포 2층\n고토 5포 3층\n1층은 잠겨 있어요").note


# 6. 거래처 이름이 품목 이름으로 끝나도 달라는 품목은 읽는다
FERT = P.reference_from_dict(
    {
        "products": [*PRICE_LISTS["agri"], {"code": "T1", "name": "퇴비", "unit": "포"}],
        "vague": VAGUE,
        "customers": [{"code": "C001", "name": "박말순"}, {"code": "C009", "name": "푸른퇴비"}],
    }
)


@pytest.mark.parametrize(
    "text",
    ["상토 3포\n푸른퇴비도 주세요", "상토 3포 푸른퇴비 주세요", "상토 3포\n푸른퇴비를 주세요"],
)
def test_a_thing_that_is_also_a_customer_name_is_not_lost(text: str) -> None:
    assert "T1" in [line.code for line in _draft(text, FERT).lines]


def test_a_customer_name_before_a_quantity_is_the_thing() -> None:
    assert [(x.code, x.qty) for x in _draft("푸른퇴비 10포 주세요", FERT).lines] == [("T1", 10)]


@pytest.mark.parametrize(
    "text", ["푸른퇴비\n상토 10포", "푸른퇴비 상토 10포", "푸른퇴비입니다 상토 10포"]
)
def test_a_customer_name_alone_is_still_not_a_line(text: str) -> None:
    assert [line.code for line in _draft(text, FERT).lines] == ["S1"]


# 7. 다른 것이 필요 없다는 말은 새 주문이다
@pytest.mark.parametrize(
    "text",
    [
        "상토 10포\n포장 필요없습니다",
        "상토 10포\n전화 필요없어요",
        "상토 10포\n지게차 필요없어요",
        "상토 10포 포장 필요없어요",
        "상토 10포\n답장은 따로 필요 없어요",
        "상토 10포\n사다리차 필요 없습니다",
    ],
)
def test_no_other_thing_needed_is_a_new_order(text: str) -> None:
    draft = _draft(text)
    assert draft.kind == "order"
    assert [(x.code, x.qty) for x in draft.lines] == [("S1", 10)]


@pytest.mark.parametrize(
    "row",
    [
        "상토 필요없어요",
        "어제 주문 필요없습니다",
        "전부 필요없어요",
        "다 필요없어요",
        "그거 필요없어요",
        "아까 시킨거 필요없어요",
        "물건 필요없어요",
        "이제 필요없어요",
        "그냥 필요없어요",
        "이번에는 필요없어요",
        "보내실 필요 없어요",
        "올 필요 없어요",
        "필요없어요",
        "신청 필요없어요",
        "요청은 필요없어요",
        "예약 필요 없습니다",
    ],
)
def test_the_order_not_needed_is_still_a_cancel(row: str) -> None:
    for text in (row, f"상토 10포\n{row}"):
        assert _draft(text).kind == "cancel"


# 낱말로 가를 수 없는 것은 주문으로 읽되 알린다
def test_an_unknown_thing_not_needed_is_told() -> None:
    assert [n for n in _maybe(_draft("상토 10포\n지게차 필요없어요")) if "지게차" in n]


# 8. 띄어 써도 붙여 쓴 것과 같다
@pytest.mark.parametrize("row", ["지게차 불러 주세요", "계좌번호 알려 주세요", "차 세워 주세요"])
def test_a_spaced_verb_does_not_block(row: str) -> None:
    draft = _draft(f"상토 10포\n{row}")
    assert not _items(draft)
    assert not _blocked(draft)


# 9. 다음 줄의 「전화」는 이 줄의 날을 바꾸지 않는다
def test_a_day_before_a_line_about_calling_is_still_asked() -> None:
    draft = _draft("상토 10포 내일모래\n전화 주세요")
    assert draft.date_ask and _blocked(draft)


def test_a_day_before_a_line_about_calling_is_still_the_delivery_day() -> None:
    assert _draft("상토 10포 12/20\n전화 주세요").delivery_date == "2026-12-20"


@pytest.mark.parametrize(
    "text",
    ["상토 10포 내일 전화 주세요", "오늘\n주문합니다\n상토 10포", "상토 10포 오늘 주문합니다"],
)
def test_a_day_of_calling_or_ordering_is_not_the_delivery_day(text: str) -> None:
    assert _draft(text).date_flag == P.DATE_GUESSED


# 11. 곳 이름에 조사가 붙지 않는다
@pytest.mark.parametrize(
    "text",
    [
        "상토 10포는 2층으로, 고토 5포는 3층으로 보내주세요",
        "상토 10포만 2층, 고토 5포만 3층",
        "상토 10포는 2층, 고토 5포는 창고",
    ],
)
def test_a_place_name_has_no_particle(text: str) -> None:
    second = "창고" if "창고" in text else "3층"
    assert _draft(text).note.startswith(f"상토 2층 / 고토 {second}")


def test_a_day_before_a_line_about_the_weather_is_as_before() -> None:
    assert _draft("상토 10포 오늘\n날씨 좋네요").date_flag == P.DATE_GUESSED


@pytest.mark.parametrize("tail", ["오전 중으로", "꼭요"])
def test_a_time_after_the_asked_two_day_word_leaves_with_it(tail: str) -> None:
    assert "모래" not in _draft(f"상토 10포 내일모래 {tail}").note


def test_a_row_named_by_a_place_makes_no_summary() -> None:
    assert "3층 3층" not in _draft("복사지 2층 1박스, 3층 2박스", OFFICE).note
