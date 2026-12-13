"""장부에 잇는 말과 비고: 기존 주문 고르기·중복 의심·뺀 줄·카드 제목(DB·네트워크 없음)."""

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace

import pytest

from intake.flows import Card
from orders import catalog, confirming
from orders import draft as drafting
from orders import ledger as books
from orders.flow import OrderFlow

REF = catalog.Reference(
    customers=(catalog.Customer(code="C001", name="박말순"),),
    products=(catalog.Product(code="F01", name="복합비료", spec="20kg", unit="포"),),
)


def _row(i: str, qty: int, at: str, by: str = "직원") -> books.Row:
    return books.Row(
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
    )


def _draft(kind: drafting.Kind, from_qty: str = "") -> drafting.Draft:
    line = drafting.Line(code="F01", qty=30, unit="포", from_qty=from_qty)
    return drafting.Draft(
        kind=kind,
        at="2026-04-14 08:15",
        date="2026-04-14",
        customer=drafting.CustomerPick("C001"),
        delivery_date="2026-04-15",
        lines=[line],
    )


LEDGER = [_row("A", 10, "2026-04-13 09:30"), _row("B", 20, "2026-04-13 11:05")]


def test_변경_후보가_여럿이면_바꾸기_전_수량과_같은_줄을_미리_고르고_시각을_보인다() -> None:
    draft = books.refresh_links(REF, _draft("change", "20"), LEDGER)
    assert draft.selected_links == ["B"]
    assert "11:05" in next(link.summary for link in draft.links if link.id == "B")


def test_변경_후보가_여럿이고_수량이_맞는_줄이_없으면_고르지_않는다() -> None:
    assert books.refresh_links(REF, _draft("change", "50"), LEDGER).selected_links == []


@pytest.mark.parametrize("kind", ["change", "cancel"])
def test_말한_품목의_주문이_없으면_하나뿐인_주문도_미리_고르지_않는다(kind: drafting.Kind) -> None:
    draft = _draft(kind)
    draft.mentioned_codes = ["F02"]
    ledger = [_row("A", 10, "2026-04-13 09:30")]
    assert books.refresh_links(REF, draft, ledger).selected_links == []
    draft.mentioned_codes = ["F01"]
    assert books.refresh_links(REF, draft, ledger).selected_links == ["A"]


def test_중복_의심_문구는_장부에_몇_줄인지와_할_일을_말한다() -> None:
    ledger = [_row("A", 10, "2026-04-13 09:30", "가"), _row("B", 10, "2026-04-13 09:40", "나")]
    (warn,) = books.refresh_links(REF, _draft("inquiry"), ledger).dup_warn
    assert "장부에 2줄" in warn and "합계 20" in warn and "두 번 들어갔는지 확인" in warn


def test_거래처를_기다리는_줄은_단가_확인_목록에_없다() -> None:
    waiting = replace(_row("W", 1, "2026-04-13 09:30"), customer_code=None)
    assert not books.needs_price(waiting)
    assert books.needs_price(_row("K", 1, "2026-04-13 09:30"))


def test_거래처가_비면_칸_이름만_말한다() -> None:
    """선택지는 화면 상태마다 달라 이름을 적지 않는다(#319)."""
    draft = _draft("order")
    draft.customer = drafting.CustomerPick()
    (miss,) = [m for m in confirming.validate(REF, draft) if m["field"] == "customer"]
    assert miss["msg"] == "거래처"


def test_동명_거래처는_카드_제목에_구분_값까지_보인다() -> None:
    twins = catalog.Reference(
        customers=(
            catalog.Customer(code="A", name="김철수", phone="010-0000-0001"),
            catalog.Customer(code="B", name="김철수", phone="010-0000-0002"),
            catalog.Customer(code="C", name="박말순", phone="010-0000-0003"),
        ),
        products=(),
    )

    def title(code: str) -> str:
        draft = _draft("order")
        draft.customer = drafting.CustomerPick(code)
        card = Card(SimpleNamespace(ai={}), drafting.draft_to_dict(draft))  # type: ignore[arg-type]
        card.extra["ref"] = twins
        return OrderFlow().customer(card)

    assert title("A") == "김철수 · 010-0000-0001"
    assert title("C") == "박말순"


def _drop(lines: list[drafting.Line], keep: int) -> str:
    draft = drafting.Draft(lines=lines[:keep])
    confirming.keep_dropped(draft, lines[keep:])
    return draft.note


def _line(raw: str, text: str = "") -> drafting.Line:
    return drafting.Line(raw=raw, line_text=text or raw)


def test_뺀_줄은_통째로_비고에_남는다() -> None:
    kept, gone = _line("석회고토 3포"), _line("비닐 1장", "비닐 1장 덮어 주세요")
    assert _drop([kept, gone], 1) == "뺀 줄: 비닐 1장 덮어 주세요"


def test_남는_줄과_같은_글에서_뺀_품목은_그_조각만_적는다() -> None:
    text = "석회고토 2포, 복합비료 1포"
    lines = [_line("석회고토 2포", text), _line("복합비료 1포", text)]
    assert _drop(lines, 1) == "뺀 줄: 복합비료 1포"


def test_한_글_줄의_품목을_다_빼면_그_줄을_한_번만_적는다() -> None:
    text = "상토 10포 지우개"
    lines = [_line("석회고토 3포"), _line("상토 10포", text), _line("지우개", text)]
    assert _drop(lines, 1) == "뺀 줄: 상토 10포 지우개"


def test_고친_비고만_장부_줄에_남는다() -> None:
    """직원이 고친 비고가 그대로 나간다(#431)."""
    draft = _draft("order")
    draft.lines.append(drafting.Line(code="F01", qty=5, unit="포"))
    draft.note = "둘 다 1층으로 변경"
    added = confirming.confirm(REF, draft, confirming.State()).added
    assert [row.note for row in added] == ["둘 다 1층으로 변경"] * 2


def _unsure(draft: drafting.Draft, name: str) -> None:
    """읽기가 그 칸을 정하지 못한 초안: 값은 비고 물음이 남는다."""
    line = draft.lines[0]
    if name == "customer":
        draft.customer = drafting.CustomerPick()
    elif name == "code":
        line.code = None
    elif name == "qty":
        line.qty = None
    else:
        draft.delivery_date = ""
    target = line if name in ("code", "qty") else draft
    target.questions.append(drafting.Question(name, "?"))


# 종류 → 남으면 확인을 막는 물음. 빠진 것은 그 종류가 장부에 쓰지 않는 칸이다.
BLOCKING: dict[drafting.Kind, set[str]] = {
    "order": {"customer", "code", "qty", "delivery"},
    "change": {"customer", "code", "qty", "delivery"},
    "cancel": {"customer", "code"},  # 수량·배송일은 취소에 쓰지 않는다
    "inquiry": {"customer"},  # 문의는 장부의 값을 바꾸지 않는다
}


@pytest.mark.parametrize("kind", BLOCKING)
def test_남은_물음은_그_칸을_쓰는_종류의_확인을_막는다(kind: drafting.Kind) -> None:
    ledger = [_row("A", 10, "2026-04-13 09:30")]

    def blocked(name: str) -> bool:
        draft = _draft(kind)
        if name:
            _unsure(draft, name)
        return bool(confirming.validate(REF, books.refresh_links(REF, draft, ledger)))

    assert not blocked("")
    assert {x for x in ("customer", "code", "qty", "delivery") if blocked(x)} == BLOCKING[kind]


@pytest.mark.parametrize("kind", ["change", "cancel"])
def test_품목을_못_정하면_하나뿐인_주문도_미리_고르지_않는다(kind: drafting.Kind) -> None:
    draft = _draft(kind)
    _unsure(draft, "code")
    ledger = [_row("A", 10, "2026-04-13 09:30")]
    assert books.refresh_links(REF, draft, ledger).selected_links == []
