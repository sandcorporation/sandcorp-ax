"""AI 비용 표기 하나: 모든 화면·PDF 가 `usd` 필터로만 그린다."""

import re
from decimal import Decimal
from pathlib import Path

from accounts.money import usd

ROOT = Path(__file__).parents[2]


def test_one_form_for_every_amount() -> None:
    assert usd(Decimal("0.0325")) == "$0.03"
    assert usd(Decimal("0.005")) == "$0.01"
    assert usd(Decimal("1234.5")) == "$1,234.50"
    assert usd(Decimal(0)) == "$0.00"
    assert usd(Decimal("0.001")) == "<$0.01"  # 한도 0.001 달러 — $0.00 으로 보이지 않는다
    assert usd(None) == "한도 없음"


def test_templates_draw_amounts_only_through_the_filter() -> None:
    # 손으로 붙인 단위(`${{ … }}`·`{{ … }} USD`)나 비용 값의 floatformat 이 없어야 한다.
    hand = re.compile(r"\$\{\{|\}\}\s*USD|(?:usd|cost)[\w.]*\|floatformat")
    found = [
        str(p.relative_to(ROOT))
        for p in ROOT.glob("*/templates/**/*.html")
        if hand.search(p.read_text(encoding="utf-8"))
    ]
    assert found == []
