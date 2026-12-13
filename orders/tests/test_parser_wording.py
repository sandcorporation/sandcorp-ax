"""해석기·초안 말 다듬기(#280 묶음 3) — DB·네트워크 없음."""

from __future__ import annotations

from dataclasses import replace

from orders import parser as P
from orders.parser import Row
from orders.tests.test_parser_regression import parse, ref


def _row(i: str, qty: int, at: str, by: str = "직원", **kw: object) -> Row:
    return Row(
        id=i,
        received_at=at[:10],
        at=at,
        by=by,
        customer_name="박말순",
        customer_code="C001",
        item_raw="복합비료",
        code="F01",
        qty=qty,
        unit="포",
        **kw,  # type: ignore[arg-type]
    )


def test_변경_후보가_여럿이면_바꾸기_전_수량과_같은_줄을_미리_고르고_시각을_보인다() -> None:
    ledger = [_row("A", 10, "2026-04-13 09:30"), _row("B", 20, "2026-04-13 11:05")]
    d = parse("복합비료 20포 말고 30포로 해줘", "박말순", "2026-04-14 08:15", ledger)
    assert d.kind == "change"
    assert d.selected_links == ["B"]
    assert "11:05" in next(link.summary for link in d.links if link.id == "B")


def test_변경_후보가_여럿이고_수량이_맞는_줄이_없으면_고르지_않는다() -> None:
    ledger = [_row("A", 10, "2026-04-13 09:30"), _row("B", 20, "2026-04-13 11:05")]
    d = parse("복합비료 50포 말고 30포로 해줘", "박말순", "2026-04-14 08:15", ledger)
    assert d.selected_links == []


def test_중복_의심_문구는_장부에_몇_줄인지와_할_일을_말한다() -> None:
    ledger = [_row("A", 10, "2026-04-13 09:30", "가"), _row("B", 10, "2026-04-13 09:40", "나")]
    d = parse("복합비료 내일 또 오는거 아니지?", "박말순", "2026-04-14 08:15", ledger)
    (warn,) = d.dup_warn
    assert "장부에 2줄" in warn and "합계 20" in warn and "두 번 들어갔는지 확인" in warn


def test_거래처_없음_말의_조사는_받침을_따른다() -> None:
    assert P.resolve_customer(ref(), "모르는이").reason == ("「모르는이」는 거래처 목록에 없음")
    assert P.resolve_customer(ref(), "없는집").reason == "「없는집」은 거래처 목록에 없음"
    assert P.resolve_customer(ref(), "ABC").reason == "「ABC」은(는) 거래처 목록에 없음"


def test_주와_요일_낱말에도_날짜가_붙는다() -> None:
    base = "2026-04-14"  # 화요일
    assert P.dated("금요일 배달", base) == "금요일(4/17) 배달"
    assert P.dated("다음주 월요일에", base) == "다음주 월요일(4/20)에"
    assert P.dated("이번 주 목요일", base) == "이번 주 목요일(4/16)"
    assert P.dated("금요일(4/17)", base) == "금요일(4/17)"


def test_지난주_다다음_주_매주_요일에는_날짜를_붙이지_않는다() -> None:
    base = "2026-04-15"  # 수요일
    assert P.dated("지난주 금요일 건", base) == "지난주 금요일 건"
    assert P.dated("저번 주 금요일", base) == "저번 주 금요일"
    assert P.dated("다다음 주 금요일", base) == "다다음 주 금요일"
    assert P.dated("매주 월요일", base) == "매주 월요일"
    assert P.dated("다음 주 금요일", base) == "다음 주 금요일(4/24)"  # 다음 주는 그대로 붙는다


def test_받은_날과_같은_요일이면_오늘로_채웠다고_알린다() -> None:
    date, flag, asks = P.delivery_from("금요일 배달", "2026-04-17")
    assert date == "2026-04-17" and "오늘로 채움" in flag and not asks
    assert P.delivery_from("금요일 배달", "2026-04-14") == ("2026-04-17", "", [])
    assert P.delivery_from("오늘 배달", "2026-04-17") == ("2026-04-17", "", [])


def test_점으로_적은_전화번호는_줄_원문에서_그대로_남는다() -> None:
    d = parse("복합비료 10포 010.1234.5678 로 연락", "박말순", "2026-04-14 08:15", [])
    assert any("010.1234.5678" in line.raw for line in d.lines)
    assert not any("010-1234-5678" in line.raw for line in d.lines)


def test_거래처를_기다리는_줄은_단가_확인_목록에_없다() -> None:
    waiting = replace(_row("W", 1, "2026-04-13 09:30"), customer_code=None)
    assert not P.needs_price(waiting)
    assert P.needs_price(_row("K", 1, "2026-04-13 09:30"))


def test_거래처가_비면_칸_이름만_말한다() -> None:
    """선택지는 화면 상태마다 달라 이름을 적지 않는다(#319)."""
    d = parse("복합비료 10포", "모르는이", "2026-04-14 08:15", [])
    (miss,) = [m for m in P.validate(ref(), d) if m["field"] == "customer"]
    assert miss["msg"] == "거래처"


def test_동명_거래처는_카드_제목에_구분_값까지_보인다() -> None:
    from types import SimpleNamespace

    from intake.flows import Card
    from orders.flow import OrderFlow

    twins = P.Reference(
        customers=(
            P.Customer(code="A", name="김철수", phone="010-0000-0001"),
            P.Customer(code="B", name="김철수", phone="010-0000-0002"),
            P.Customer(code="C", name="박말순", phone="010-0000-0003"),
        ),
        products=(),
    )

    def title(code: str) -> str:
        d = parse("복합비료 10포", "박말순", "2026-04-14 08:15", [])
        d.customer = P.CustomerPick(code)
        card = Card(SimpleNamespace(ai={}), P.draft_to_dict(d))  # type: ignore[arg-type]
        card.extra["ref"] = twins
        return OrderFlow().customer(card)

    assert title("A") == "김철수 · 010-0000-0001"
    assert title("C") == "박말순"


def test_품목_줄은_그_글_줄_전체를_들고_다닌다() -> None:
    text = "본관, 상토 10포, 비료 5포 3층으로\n고토 2포"
    lines = P.build_lines(ref(), text)
    assert [line.line_text for line in lines] == [text.split("\n")[0]] * 2 + ["고토 2포"]


def test_아주_긴_글_줄은_품목_조각만_남긴다() -> None:
    (line,) = P.build_lines(ref(), "안녕하세요 " * 100 + ", 상토 10포")
    assert line.line_text == "" and line.raw == "상토 10포"
