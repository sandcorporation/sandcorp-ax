"""카드·목록 품목 문구(#141)."""

import pytest

from intake import flows
from intake.models import Message
from orders import parser as P
from orders.flow import OrderFlow
from orders.tests.test_parser_regression import parse, ref


def _items(text: str) -> list[str]:
    draft = parse(text, "편옥자", "2026-04-14 09:00", [])
    card = flows.Card(Message(), draft, extra={"ref": ref()})
    return OrderFlow().items(card)


def test_품목_미정이면_원문에_든_수량을_다시_붙이지_않는다() -> None:
    assert _items("비닐 8롤") == ["비닐 8롤"]
    assert _items("비닐 20롤 부탁해요") == ["비닐 20롤 부탁해요"]


def test_품목이_정해지면_이름에_수량을_붙인다() -> None:
    (item,) = _items("상토 5포")
    assert item.endswith(" 5포") and not item.startswith("상토 5포")


def test_같은_문구의_품목_미정_줄은_요약에_한_번만() -> None:
    """원문 한 문장에서 나온 품목 미정 줄이 여럿이어도 카드·목록 요약엔 한 번(#162)."""
    text = "유박비료 5포랑 고추지주대 30개 금요일까지 부탁드립니다"
    empty = P.Reference()  # 품목 목록이 빈 회사 — 두 줄 다 품목 미정
    draft = P.parse(empty, text, sender="푸른들영농 이실장", at="2026-04-14 09:00", ledger=[])
    assert len(draft.lines) == 2 and {line.raw for line in draft.lines} == {text}
    card = flows.Card(Message(), draft, extra={"ref": empty})
    assert OrderFlow().items(card) == [text]


@pytest.mark.parametrize("phone", ["010-7777-0001", "010 7777 0001", "010.7777.0001"])
def test_전화번호는_품목_줄이_되지_않는다(phone: str) -> None:
    text = f"복합비료 3포 전화 {phone}\n상토 2포 전화 {phone}"
    draft = parse(text, "편옥자", "2026-04-14 09:00", [])
    assert [line.qty_raw for line in draft.lines] == [3, 2]


def test_전화번호만_있는_줄은_품목_줄을_만들지_않는다() -> None:
    draft = parse("010-8888-0004\n상토 5포", "편옥자", "2026-04-14 09:00", [])
    assert [line.qty_raw for line in draft.lines] == [5]
    assert P.find_qtys("010-8888-0004") == []


def test_거래처_이름_주소_이음말은_품목_줄에_들지_않는다() -> None:
    """품목 목록이 빈 회사에서도 품목 이름만 줄이 된다(#259)."""
    text = (
        "김철수 사장님 내일 오전에 복합비료 20포 하고 상토 10포 보내주세요. "
        "주소는 솔내읍 1번지예요."
    )
    draft = P.parse(P.Reference(), text, today="2026-04-14")
    assert [(line.item, line.qty, line.unit) for line in draft.lines] == [
        ("복합비료", 20, "포"),
        ("상토", 10, "포"),
    ]
    for line in draft.lines:
        for word in ("김철수", "사장님", "솔내읍", "번지", "하고"):
            assert word not in line.item and word not in line.item_reason
