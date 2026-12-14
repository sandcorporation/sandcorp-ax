"""시제품의 주문 글에서 나온 초안을 장부에 확인·기록한다(DB·네트워크 없음). 초안은 저장한 dict."""

from __future__ import annotations

import json
import re
from functools import cache
from pathlib import Path
from typing import Any

import pytest

from orders import catalog, confirming, dispatch, units
from orders import draft as drafting
from orders import ledger as books
from orders.tests import stored

DATA = Path(__file__).parent / "data"


@cache
def ref() -> catalog.Reference:
    return catalog.reference_from_dict(json.loads((DATA / "reference.json").read_text()))


def fresh() -> confirming.State:
    return confirming.State(ledger=stored.april_rows())


SAMPLES: list[dict[str, str]] = json.loads((DATA / "april.json").read_text())["samples"]


def sample(no: str) -> dict[str, str]:
    return next(s for s in SAMPLES if s["no"] == no)


def parse(text: str, sender: str, at: str, ledger: list[books.Row], **kw: Any) -> drafting.Draft:
    return stored.draft(ref(), text, sender, at, ledger, **kw)


def draft_of(no: str, state: confirming.State | None = None) -> drafting.Draft:
    s = sample(no)
    return parse(s["text"], s["sender"], s["at"], (state or fresh()).ledger)


def ids(d: drafting.Draft) -> list[str]:
    return [link.id for link in d.links]


def separate(d: drafting.Draft, ledger: list[books.Row]) -> drafting.Draft:
    """장부 중복 경고에서 「따로 넣기」."""
    for x in books.find_duplicates(ref(), d, ledger):
        d.lines[x.line].dup_ok = [r.id for r in x.rows]
    return d


def confirm(d: drafting.Draft, st: confirming.State) -> confirming.Confirmed:
    return confirming.confirm(ref(), d, st)


def validate(d: drafting.Draft, ledger: list[books.Row] | None = None) -> list[confirming.Missing]:
    return confirming.validate(ref(), d, ledger)


def no_new_row(before: confirming.State, after: confirming.State) -> None:
    assert len(after.ledger) == len(before.ledger), "장부 줄 수가 늘었음"


def row(st: confirming.State, row_id: str) -> books.Row:
    return next(r for r in st.ledger if r.id == row_id)


def unit_miss(d: drafting.Draft, ledger: list[books.Row]) -> list[confirming.Missing]:
    return [m for m in validate(d, ledger) if m["field"] == "line0.unit"]


def dup_miss(d: drafting.Draft, ledger: list[books.Row]) -> list[confirming.Missing]:
    return [m for m in validate(d, ledger) if m["field"].endswith(".dup")]


def pick_item(line: drafting.Line, code: str) -> None:
    """화면의 「지난 주문」 후보·품목 고르기와 같은 동작."""
    line.code = code
    if line.qty_raw is not None:
        units.apply_unit(ref(), line)
    elif not line.unit:
        p = ref().product(code)
        assert p
        line.unit = p.unit


def dups(d: drafting.Draft, ledger: list[books.Row]) -> list[list[str]]:
    return [[r.id for r in x.rows] for x in books.find_duplicates(ref(), d, ledger)]


# ── 시범계획 시험 사례 ──────────────────────────────────────────────────────────────────


def test_01_색으로_부른_품목은_비우고_지난_주문_후보() -> None:
    d = draft_of("01")
    assert d.kind == "order"
    assert d.customer.code == "C001"
    assert len(d.lines) == 1
    line = d.lines[0]
    assert line.code is None
    assert "파란거" in line.item_reason
    assert (line.qty, line.unit) == (10, "포")
    assert d.ref_past
    assert any(o.code == "F01" for o in d.past_orders)
    assert any(m["field"] == "line0.code" for m in validate(d))


def test_10_취소는_새_줄_없이_기존_주문을_취소() -> None:
    st = fresh()
    d = draft_of("10", st)
    assert d.kind == "cancel"
    assert d.customer.code == "C009"
    assert d.selected_links == ["S08"]
    r = confirm(d, st)
    no_new_row(st, r.state)
    assert row(r.state, "S08").status == "취소"


def test_12_덜_왔다는_말은_확인_요청() -> None:
    st = fresh()
    d = draft_of("12", st)
    assert d.kind == "inquiry"
    assert d.lines == []
    assert "S01" in ids(d)
    r = confirm(d, st)
    no_new_row(st, r.state)
    assert "스무포" in row(r.state, "S01").check
    assert any(h.to == "접수 확인" for h in r.state.handoffs)


def test_05_약_사진_문의는_상담팀으로_답은_만들지_않음() -> None:
    st = fresh()
    d = draft_of("05", st)
    assert d.kind == "other"
    assert d.consult.needed
    assert d.photo
    assert d.lines == []
    assert not hasattr(d, "answer") and not hasattr(d, "reply") and not hasattr(d.consult, "answer")
    r = confirm(d, st)
    no_new_row(st, r.state)
    assert any(h.to == "상담팀" for h in r.state.handoffs)


def test_18_그_약_두병은_품목_비우고_상담팀_따로() -> None:
    st = fresh()
    d = draft_of("18", st)
    assert d.kind == "order"
    assert len(d.lines) == 1
    assert d.lines[0].code is None
    assert (d.lines[0].qty, d.lines[0].unit) == (2, "병")
    assert d.consult.needed
    assert any(h.to == "상담팀" for h in d.handoffs)
    d.lines[0].code = "P02"
    r = confirm(d, st)
    assert len(r.state.ledger) == len(st.ledger) + 1
    assert any(h.to == "상담팀" for h in r.state.handoffs)


# ── 회사 카톡 표본 나머지 ───────────────────────────────────────────────────────────────


def test_11_진딧물약_세병_오늘_꼭() -> None:
    d = draft_of("11")
    assert d.customer.code == "C010"
    assert (d.lines[0].code, d.lines[0].qty, d.lines[0].unit) == ("P02", 3, "병")
    assert d.delivery_date == "2026-04-15"
    assert d.date_flag == ""
    assert "오늘 꼭" in d.note
    assert d.lines[0].price is None, "단가가 채워짐"
    assert validate(d) == []


def test_15_동명_거래처_확인_요청과_중복_의심() -> None:
    d = draft_of("15")
    assert d.kind == "inquiry"
    assert d.customer.code is None
    assert d.customer.candidates == ["C004", "C016"]
    assert any("전화번호가 같음" in w for w in d.warnings)
    assert sorted(ids(d)) == ["S02", "S04"]
    assert len(d.dup_warn) == 1 and "합계 200" in d.dup_warn[0]
    assert any(m["field"] == "customer" for m in validate(d))


def test_20_말뚝_아직_안왔어는_지주대_주문에_연결() -> None:
    st = fresh()
    d = draft_of("20", st)
    assert d.kind == "inquiry"
    assert ids(d) == ["S10"]
    no_new_row(st, confirm(d, st).state)


def test_22_계산서_단가_문의는_경리_담당영업으로() -> None:
    st = fresh()
    d = draft_of("22", st)
    assert d.kind == "other"
    assert d.customer.code == "C005"
    assert d.lines == []
    to = [h.to for h in d.handoffs]
    assert "경리" in to
    assert "담당영업(성영업)" in to
    no_new_row(st, confirm(d, st).state)


# ── 동명 거래처 ─────────────────────────────────────────────────────────────────────────


def test_동명_거래처는_비우고_마을로_고름() -> None:
    st = fresh()
    d = parse("점적 4롤", "김영수", "2026-04-14 10:00", st.ledger)
    assert d.customer.code is None
    assert d.customer.candidates == ["C011", "C012"]
    labels = [catalog.customer_label(ref(), ref().customer(c)) for c in d.customer.candidates]
    assert any("두물면" in x for x in labels) and any("청계면" in x for x in labels)
    assert [m["field"] for m in validate(d)] == ["customer"]
    with pytest.raises(confirming.MissingFields):
        confirm(d, st)
    confirming.set_customer(ref(), d, "C012", st.ledger)
    with pytest.raises(confirming.MissingFields, match="같은 주문"):
        confirm(d, st)
    r = confirm(separate(d, st.ledger), st)
    last = r.state.ledger[-1]
    assert last.customer_code == "C012"
    assert last.price is None


# ── 규칙 ────────────────────────────────────────────────────────────────────────────────


def test_변경은_기존_줄_수량만_바꿈() -> None:
    st = fresh()
    d = parse("비닐 20 말고 30롤로 해줘", "노일환", "2026-04-14 08:15", st.ledger)
    assert d.kind == "change"
    assert d.selected_links == ["S05"]
    r = confirm(d, st)
    no_new_row(st, r.state)
    s05 = row(r.state, "S05")
    assert (s05.qty, s05.unit, s05.code) == (30, "롤", "M01")
    assert "20 → 30롤" in s05.note


def test_출고된_주문은_취소_후보에_없음() -> None:
    d = parse("진딧물약 취소", "반영순", "2026-04-15 09:00", fresh().ledger)
    assert d.kind == "cancel"
    assert d.links == []
    assert any(m["field"] == "links" for m in validate(d))


def test_확인한_줄의_단가는_비움() -> None:
    st = fresh()
    r = confirm(separate(draft_of("06", st), st.ledger), st)
    added = r.state.ledger[len(st.ledger) :]
    assert len(added) == 2
    assert all(x.price is None for x in added)


def test_배차표는_배송일별_취소_제외_단가_칸_없음() -> None:
    st = fresh()
    st = confirm(separate(draft_of("11", st), st.ledger), st).state
    rows = dispatch.dispatch_rows(ref(), st.ledger, "2026-04-15")
    assert len(rows) == 1
    assert [k for k in rows[0] if k != "id"] == [
        "date", "driver", "seq", "customer", "twin", "apart",
        "phone", "item", "qty", "note", "alert",
        "cancelled", "duplicated",
    ]  # fmt: skip
    assert rows[0]["twin"] == "솔내읍"


# ── 단위 불일치 ─────────────────────────────────────────────────────────────────────────


def test_지난_주문으로_채워도_단위가_다르면_막힘() -> None:
    st = fresh()
    d = draft_of("18", st)
    past = next((o for o in d.past_orders if o.code == "P01"), None)
    assert past, "지난 주문 후보에 말끔탄 없음"
    pick_item(d.lines[0], past.code)
    assert d.lines[0].unit == "병"
    m = unit_miss(d, st.ledger)
    assert len(m) == 1
    assert "봉" in m[0]["msg"]
    with pytest.raises(confirming.MissingFields, match=r"빈 칸: .*단위"):
        confirm(d, st)
    d.lines[0].unit = "봉"
    assert unit_miss(d, st.ledger) == []


def test_해석기가_채운_줄도_단위가_다르면_막힘() -> None:
    d = parse("말끔탄 두병", "편옥자", "2026-04-20 09:00", [])
    assert (d.lines[0].code, d.lines[0].qty, d.lines[0].unit) == ("P01", 2, "병")
    assert len(unit_miss(d, [])) == 1
    with pytest.raises(confirming.MissingFields):
        confirm(d, fresh())


def test_사람이_품목을_바꿔_단위가_어긋나도_막힘() -> None:
    d = parse("진딧물약 세병", "반영순", "2026-04-20 09:00", [])
    assert unit_miss(d, []) == []
    pick_item(d.lines[0], "S01")
    assert len(unit_miss(d, [])) == 1
    b = drafting.Line(unit="병")
    d.lines = [b]
    pick_item(b, "M01")
    b.qty = 2
    assert len(unit_miss(d, [])) == 1


def test_정해진_환산은_막지_않음() -> None:
    d = parse("고추말뚝 오백개", "선우길", "2026-04-20 09:00", [])
    assert validate(d, []) == []


# ── 장부 중복 ───────────────────────────────────────────────────────────────────────────


def test_01_지난_주문과_겹치면_막히고_따로_넣기_뒤_확인() -> None:
    st = fresh()
    d = draft_of("01", st)
    pick_item(d.lines[0], "F01")
    found = books.find_duplicates(ref(), d, st.ledger)
    assert [(x.line, [r.id for r in x.rows]) for x in found] == [(0, ["S01"])]
    assert found[0].rows[0].summary
    assert len(dup_miss(d, st.ledger)) == 1
    with pytest.raises(confirming.MissingFields, match="장부에 같은 주문: 1줄"):
        confirm(d, st)
    d.lines[0].dup_ok = ["S01"]
    assert dup_miss(d, st.ledger) == []
    assert len(confirm(d, st).state.ledger) == len(st.ledger) + 1


def test_06_상토_지주대가_장부과_겹침() -> None:
    st = fresh()
    d = draft_of("06", st)
    found = books.find_duplicates(ref(), d, st.ledger)
    assert [(x.line, [r.id for r in x.rows]) for x in found] == [(0, ["S09"]), (1, ["S10"])]
    assert len(dup_miss(d, st.ledger)) == 2


def test_11_출고된_줄과도_겹침() -> None:
    st = fresh()
    d = draft_of("11", st)
    assert dups(d, st.ledger) == [["S13"]]
    with pytest.raises(confirming.MissingFields):
        confirm(d, st)


def test_18_말끔탄_2봉은_S16과_겹침() -> None:
    st = fresh()
    d = draft_of("18", st)
    pick_item(d.lines[0], "P01")
    d.lines[0].unit = "봉"
    assert dups(d, st.ledger) == [["S16"]]


def test_취소_수량_다름_먼_날은_중복_아님() -> None:
    st = fresh()
    st = confirm(draft_of("10", st), st).state
    a = parse("웃거름 15포", "탁재열", "2026-04-14 09:00", st.ledger)
    assert books.find_duplicates(ref(), a, st.ledger) == []
    b = parse("상토 20포", "선우길", "2026-04-14 09:00", st.ledger)
    assert books.find_duplicates(ref(), b, st.ledger) == []
    c = parse("상토 30포", "선우길", "2026-04-20 09:00", st.ledger)
    assert books.find_duplicates(ref(), c, st.ledger) == []


def test_같은_카톡을_두_번_확인하면_두번째는_막힘() -> None:
    st = fresh()
    st = confirm(parse("복합비료 7포", "방순임", "2026-04-20 09:00", st.ledger), st).state
    again = parse("복합비료 7포", "방순임", "2026-04-20 09:05", st.ledger)
    assert len(books.find_duplicates(ref(), again, st.ledger)) == 1
    with pytest.raises(confirming.MissingFields):
        confirm(again, st)


def test_따로_넣기는_고른_줄에만() -> None:
    st = fresh()
    d = parse("상토 30포", "선우길", "2026-04-14 09:00", st.ledger)
    d.lines[0].dup_ok = ["S09"]
    assert dup_miss(d, st.ledger) == []
    e = parse("복합비료 10포", "박말순", "2026-04-13 09:00", st.ledger)
    e.lines[0].dup_ok = ["S09"]
    assert len(dup_miss(e, st.ledger)) == 1


# ── 시연 피드백 ─────────────────────────────────────────────────────────────────────────


def test_중복_경고에_누가_언제() -> None:
    st = fresh()
    st = confirm(
        parse("복합비료 7포", "방순임", "2026-04-20 09:00", st.ledger, source="전화"), st
    ).state
    d = parse("복합비료 7포", "방순임", "2026-04-20 11:00", st.ledger)
    o = books.find_duplicates(ref(), d, st.ledger)[0].rows[0].origin
    assert "4/20 09:00" in o and "전화" in o and "입력 한" in o
    s = books.find_duplicates(ref(), draft_of("11"), fresh().ledger)[0].rows[0].origin
    assert "4/15 · 4월 장부 · 입력 한" in s


def test_정기_반복과_더_갖다줘는_멈추지_않음() -> None:
    st = fresh()
    a = parse("상토 30포", "선우길", "2026-04-16 09:00", st.ledger)
    assert books.find_duplicates(ref(), a, st.ledger) == []
    b = parse("상토 30포", "선우길", "2026-04-15 09:00", st.ledger)
    assert len(books.find_duplicates(ref(), b, st.ledger)) == 1, "하루 차이는 경고"
    for text in ("상토 삼십포 더 갖다줘", "상토 30포 하나 더 보내줘요", "상토 30포 추가로"):
        c = parse(text, "선우길", "2026-04-14 09:00", st.ledger)
        assert c.kind == "order", text
        assert validate(c, st.ledger) == [], text


def test_단위를_한번_정하면_다음엔_안_물음() -> None:
    st = fresh()
    d = draft_of("18", st)
    d.lines[0].code = "P01"
    units.apply_unit(ref(), d.lines[0], d)
    d.lines[0].unit = "봉"
    got = confirm(separate(d, st.ledger), st)
    st = got.state
    assert got.units == {("C006", "P01", "병"): ("봉", 1)}

    def recall(customer: str, item: str, said: str) -> tuple[str, float] | None:
        return got.units.get((customer, item, said))

    other = parse("말끔탄 세병", "반영순", "2026-04-25 09:00", st.ledger)
    confirming.set_customer(ref(), other, other.customer.code, st.ledger, recall)
    assert len(unit_miss(other, st.ledger)) == 1
    confirming.set_customer(ref(), other, "C006", st.ledger, recall)
    assert (other.lines[0].qty, other.lines[0].unit) == (3, "봉")
    assert validate(other, st.ledger) == []


@pytest.mark.parametrize(
    ("text", "sender"),
    [("열 포만 왔네 스무 포라 했잖아", "박말순"), ("말뚝 아직 안 왔어", "선우길")],
)
def test_주문_아닌_말은_넘길_일로(text: str, sender: str) -> None:
    st = fresh()
    d = parse(text, sender, "2026-04-17 08:00", st.ledger)
    assert d.kind == "inquiry"
    r = confirm(d, st)
    no_new_row(st, r.state)
    assert any(h.to == "접수 확인" for h in r.state.handoffs)


def test_변경_20롤_말고_30롤() -> None:
    st = fresh()
    d = parse("20롤 말고 30롤로 해줘", "노일환", "2026-04-14 08:15", st.ledger)
    assert d.kind == "change"
    r = confirm(d, st)
    no_new_row(st, r.state)
    assert (row(r.state, "S05").qty, row(r.state, "S05").unit) == (30, "롤")


def test_인쇄한_배차표_주문을_취소하면_표시와_배차_넘김() -> None:
    st = fresh()
    st = confirm(separate(draft_of("11", st), st.ledger), st).state
    (printed,) = dispatch.dispatch_rows(ref(), st.ledger, "2026-04-15")
    row(st, printed["id"]).printed = True
    c = parse("진딧물약 취소", "반영순", "2026-04-15 09:00", st.ledger)
    assert len(c.selected_links) == 1
    r = confirm(c, st)
    rows = dispatch.dispatch_rows(ref(), r.state.ledger, "2026-04-15")
    assert len(rows) == 1
    assert rows[0]["cancelled"]
    assert re.search("인쇄 후 취소", rows[0]["alert"])
    assert any(h.to == "배차" for h in r.state.handoffs)
    s2 = fresh()
    s2 = confirm(separate(draft_of("11", s2), s2.ledger), s2).state
    s2 = confirm(parse("진딧물약 취소", "반영순", "2026-04-15 09:00", s2.ledger), s2).state
    assert dispatch.dispatch_rows(ref(), s2.ledger, "2026-04-15") == []


def test_인쇄_후_변경도_표시() -> None:
    st = fresh()
    row(st, "S05").printed = True
    r = confirm(parse("비닐 20 말고 30롤로 해줘", "노일환", "2026-04-14 08:15", st.ledger), st)
    assert "인쇄 후 변경 20 → 30롤" in row(r.state, "S05").alert


def test_저번거랑_같은거는_최근_3개_날짜_포함() -> None:
    st = fresh()
    for text, at in (("상토 5포", "2026-04-18 09:00"), ("복합비료 3포", "2026-04-19 09:00")):
        st = confirm(parse(text, "남궁현", at, st.ledger), st).state
    d = parse("저번거랑 같은거 열포", "남궁현", "2026-04-21 09:00", st.ledger)
    assert [o.code for o in d.past_orders] == ["F01", "M05", "M03"]
    assert [o.date for o in d.past_orders] == ["2026-04-19", "2026-04-18", "2026-04-15"]
    assert all(re.match(r"^\d+/\d+ ", o.summary) for o in d.past_orders)


def test_밭으로는_비고에서_배차표로() -> None:
    st = fresh()
    st = confirm(parse("퇴비 백포 밭으로", "탁재열", "2026-04-20 09:00", st.ledger), st).state
    assert "밭으로" in dispatch.dispatch_rows(ref(), st.ledger, "2026-04-21")[0]["note"]


def test_전화_영업_경로() -> None:
    st = fresh()
    st = confirm(
        parse("상토 5포", "방순임", "2026-04-20 09:00", st.ledger, source="영업"), st
    ).state
    assert st.ledger[-1].source == "영업"


def test_단가_미확인_줄만() -> None:
    st = fresh()
    st = confirm(parse("상토 5포", "방순임", "2026-04-20 09:00", st.ledger), st).state
    assert [r.id for r in st.ledger if books.needs_price(r)] == ["K1"]
