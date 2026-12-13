"""카드·목록 품목 문구(#141)."""

from intake import flows
from intake.models import Message
from orders import catalog
from orders import draft as drafting
from orders.flow import OrderFlow

REF = catalog.Reference(
    products=(catalog.Product(code="M05", name="원예용 상토", spec="50L", unit="포"),)
)


def _line(raw: str, qty: int, unit: str, code: str | None = None) -> drafting.Line:
    return drafting.Line(raw=raw, code=code, qty_raw=qty, qty=qty, unit=unit)


def _items(*lines: drafting.Line) -> list[str]:
    card = flows.Card(Message(), drafting.draft_to_dict(drafting.Draft(lines=list(lines))))
    card.extra["ref"] = REF
    return OrderFlow().items(card)


def test_품목_미정이면_원문에_든_수량을_다시_붙이지_않는다() -> None:
    assert _items(_line("비닐 8롤", 8, "롤")) == ["비닐 8롤"]
    assert _items(_line("비닐 20롤 부탁해요", 20, "롤")) == ["비닐 20롤 부탁해요"]


def test_품목이_정해지면_이름에_수량을_붙인다() -> None:
    assert _items(_line("상토 5포", 5, "포", "M05")) == ["원예용 상토 5포"]


def test_같은_문구의_품목_미정_줄은_요약에_한_번만() -> None:
    """원문 한 문장에서 나온 품목 미정 줄이 여럿이어도 카드·목록 요약엔 한 번(#162)."""
    text = "유박비료 5포랑 고추지주대 30개 금요일까지 부탁드립니다"
    assert _items(_line(text, 5, "포"), _line(text, 30, "개")) == [text]
