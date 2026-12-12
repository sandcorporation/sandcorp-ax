"""확인할 건의 기존 주문 후보는 거래처별로 한 번 묶고 초안마다 장부를 다시 훑지 않는다(#66)."""

import json
from functools import cache
from pathlib import Path

import pytest

from orders import flow
from orders import parser as P

DATA = Path(__file__).parent / "data" / "reference.json"
TODAY = "2026-04-14"


@cache
def ref() -> P.Reference:
    return P.reference_from_dict(json.loads(DATA.read_text()))


def _ledger(per_customer: int) -> list[P.Row]:
    codes = [c.code for c in ref().customers]
    product = ref().products[0].code
    return [
        P.Row(f"r{c}-{i}", TODAY, by="한", customer_code=c, code=product, qty=1, unit="포")
        for c in codes
        for i in range(per_customer)
    ]


def test_ledger_walked_once_not_per_draft(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = 0
    real = P.row_summary

    def counted(r: P.Reference, row: P.Row, **kwargs: bool) -> str:
        nonlocal calls
        calls += 1
        return real(r, row, **kwargs)

    monkeypatch.setattr(P, "row_summary", counted)
    index = flow.LinkIndex(ref(), _ledger(5))
    draft = P.parse(ref(), "상토 사십포로 바꿔줘요", today=TODAY)
    flow._link_picker(index, draft, [])
    one = calls
    for _ in range(9):
        flow._link_picker(index, draft, [])
    assert one > 0
    assert calls == one


def test_picker_still_lists_every_customer() -> None:
    rows = _ledger(2)
    draft = P.parse(ref(), "상토 사십포로 바꿔줘요", today=TODAY)
    picker = flow._link_picker(flow.LinkIndex(ref(), rows), draft, [])
    assert {link.id for _, link in picker.links} == {r.id for r in rows}
    assert picker.count == 0
