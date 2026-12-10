"""카드·목록 품목 문구(#141)."""

from intake import flows
from intake.models import Message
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
