"""저장해 둔 초안(dict)과 장부 줄 — 읽기가 아니라 확인·장부 길을 보는 시험만.

장부에 잇는 것(지난 주문·기존 주문 후보·중복 의심)은 꺼낼 때 지금 코드로 다시 한다.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path

from orders import draft as drafting
from orders import ledger as books
from orders.catalog import Reference

_DATA = json.loads((Path(__file__).parent / "data" / "stored.json").read_text())

PRICE_LISTS = {
    "agri": [
        {"code": "S1", "name": "상토", "spec": "50L", "unit": "포"},
        {"code": "N1", "name": "비료", "spec": "20kg", "unit": "포"},
        {"code": "F1", "name": "들찬 복합비료 21-17-17", "spec": "20kg", "unit": "포"},
        {"code": "M1", "name": "멀칭비닐", "spec": "0.02x90", "unit": "롤"},
        {"code": "K1", "name": "말뚝", "spec": "", "unit": "개"},
        {"code": "G1", "name": "고토", "spec": "20kg", "unit": "포"},
    ],
    "office": [
        {"code": "P1", "name": "복사지", "spec": "80g", "unit": "박스"},
        {"code": "W1", "name": "생수", "spec": "500ml", "unit": "병"},
        {"code": "B1", "name": "볼펜", "spec": "", "unit": "EA"},
        {"code": "H1", "name": "호치키스", "spec": "", "unit": "개"},
    ],
}
VAGUE = [{"pattern": "약", "candidates": [], "why": "약 이름 없음"}]


def key(
    ref: Reference,
    text: str,
    sender: str,
    at: str,
    today: str,
    source: str,
    unit_memory: dict[str, drafting.UnitMemo],
) -> str:
    """같은 글도 단가표·보낸 사람·시각·기억한 단위에 따라 초안이 다르다."""
    products = ",".join(p.code for p in ref.products)
    return " | ".join([products, sender, at, today, source, ",".join(sorted(unit_memory)), text])


def draft(
    ref: Reference,
    text: str,
    sender: str = "",
    at: str = "",
    ledger: Sequence[books.Row] = (),
    *,
    today: str = "",
    source: str = "카톡",
    unit_memory: dict[str, drafting.UnitMemo] | None = None,
) -> drafting.Draft:
    memory = unit_memory or {}
    data = _DATA["drafts"][key(ref, text, sender, at, today, source, memory)]
    found = drafting.draft_from_dict(data)
    found.unit_memory = dict(memory)
    if found.ref_past:
        found.past_orders = books.past_orders(ref, found, ledger)
    return books.refresh_links(ref, found, ledger)


def april_rows() -> list[books.Row]:
    """4월 장부 표본의 줄."""
    return [books.Row(**row) for row in _DATA["april_rows"]]
