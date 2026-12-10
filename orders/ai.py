"""주문 흐름이 AI 단계에 묻는 것: 파서가 비운 칸(거래처·품목·수량)과 기준 자료에 있는 후보.

묻기·한도·비용 기록은 틀(`intake.ai`)이 한다.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from sandcorp_kit.ai import prompts

from intake.flows import AiAsk
from orders import parser, reference

PURPOSE = "orders.fill"

prompts.default_prompt(
    PURPOSE,
    system=(
        "농자재 도매상의 주문 메시지에서 비어 있는 칸만 채운다. 거래처·품목은 주어진 후보의 "
        "코드만 쓴다. 확실하지 않으면 null."
    ),
    template=("메시지:\n{{ text }}\n\n{{ lists }}채울 칸:\n{{ blanks }}"),
    params={"max_tokens": 512},
    output_schema={
        "type": "object",
        "properties": {
            "customer": {"type": ["string", "null"]},
            "lines": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "line": {"type": "integer"},
                        "code": {"type": ["string", "null"]},
                        "qty": {"type": ["number", "null"]},
                    },
                    "required": ["line"],
                },
            },
        },
        "required": ["lines"],
    },
)


def blanks(draft: parser.Draft, skip: Iterable[str]) -> list[str]:
    """AI에 물을 칸: 파서가 비웠고 설정이 막지 않은 것. `customer`·`item:<줄>`·`qty:<줄>`."""
    skip = set(skip)
    found: list[str] = []
    if draft.kind != "order":
        return found
    if draft.customer.code is None and "customer" not in skip:
        found.append("customer")
    for i, line in enumerate(draft.lines):
        if line.code is None and "item" not in skip:
            found.append(f"item:{i}")
        if line.qty is None and "qty" not in skip:
            found.append(f"qty:{i}")
    return found


def _blank_text(draft: parser.Draft, wanted: list[str]) -> str:
    rows = []
    for name in wanted:
        if name == "customer":
            rows.append("- 거래처")
            continue
        what, _, index = name.partition(":")
        raw = draft.lines[int(index)].raw
        rows.append(f"- {index}줄 {'품목' if what == 'item' else '수량'}: {raw}")
    return "\n".join(rows)


def _number(value: object) -> parser.Number | None:
    if isinstance(value, bool) or not isinstance(value, int | float) or value <= 0:
        return None
    return int(value) if float(value).is_integer() else float(value)


def candidates(ref: parser.Reference, wanted: list[str], answer: object) -> dict[str, Any]:
    """모델 답에서 물은 칸의, 기준 자료에 있는 값만 남긴다."""
    found: dict[str, Any] = {}
    if not isinstance(answer, dict):
        return found
    customer = answer.get("customer")
    if "customer" in wanted and isinstance(customer, str) and ref.customer(customer):
        found["customer"] = [customer]
    lines: dict[str, dict[str, Any]] = {}
    for row in answer.get("lines") or []:
        if not isinstance(row, dict) or not isinstance(row.get("line"), int):
            continue
        index = row["line"]
        one: dict[str, Any] = {}
        code = row.get("code")
        if f"item:{index}" in wanted and isinstance(code, str) and ref.product(code):
            one["code"] = [code]
        qty = _number(row.get("qty"))
        if f"qty:{index}" in wanted and qty is not None:
            one["qty"] = qty
        if one:
            lines[str(index)] = one
    if lines:
        found["lines"] = lines
    return found


CUSTOMER_LIMIT = 8
"""AI 요청에 싣는 거래처 후보 상한. 장부 크기와 무관하다."""
PRODUCT_LIMIT = 5
"""품목 칸 하나에 싣는 품목 후보 상한. 줄 수는 메시지가 정한다."""

_NOISE = re.compile(r"[\s\d\W_]+")


def _grams(value: str) -> tuple[set[str], set[str]]:
    """글자·두 글자 묶음. 공백·숫자·기호는 뺀다."""
    plain = _NOISE.sub("", value.lower())
    return set(plain), {plain[i : i + 2] for i in range(len(plain) - 1)}


def _score(words: Iterable[str], query: tuple[set[str], set[str]]) -> int:
    chars, pairs = _grams(" ".join(words))
    return 10 * len(pairs & query[1]) + len(chars & query[0])


def _top(scored: Iterable[tuple[int, str]], limit: int) -> list[str]:
    ranked = sorted((item for item in scored if item[0] > 0), key=lambda item: -item[0])
    return [code for _, code in ranked[:limit]]


@dataclass(frozen=True)
class Shortlist:
    """물을 칸마다 입력 글로 좁힌 후보 코드. 빈 목록이면 그 칸은 묻지 않는다."""

    customers: list[str]
    products: dict[int, list[str]]


def shortlist(ref: parser.Reference, draft: parser.Draft, wanted: list[str]) -> Shortlist:
    """이름·별칭이 입력 글에 가까운 후보만 고른다. AI 호출과 떨어져 있어 어디서나 부를 수 있다."""
    customers: list[str] = []
    if "customer" in wanted:
        query = _grams(f"{draft.sender} {draft.text}")
        scored = (
            (_score((c.name, c.base, c.contact, c.village), query), c.code) for c in ref.customers
        )
        known = [code for code in draft.customer.candidates if ref.customer(code)]
        customers = list(dict.fromkeys([*known, *_top(scored, CUSTOMER_LIMIT)]))[:CUSTOMER_LIMIT]
    products: dict[int, list[str]] = {}
    for name in wanted:
        what, _, index = name.partition(":")
        if what != "item":
            continue
        line = draft.lines[int(index)]
        query = _grams(line.raw)
        scored = ((_score((p.name, *p.aliases), query), p.code) for p in ref.products)
        known = [code for code in line.item_cands if ref.product(code)]
        found = list(dict.fromkeys([*known, *_top(scored, PRODUCT_LIMIT)]))[:PRODUCT_LIMIT]
        if found:
            products[int(index)] = found
    return Shortlist(customers, products)


def _answerable(wanted: list[str], short: Shortlist) -> list[str]:
    """후보가 없는 거래처·품목 칸은 묻지 않는다(확인 필요로 남는다)."""
    keep = []
    for name in wanted:
        what, _, index = name.partition(":")
        if name == "customer" and not short.customers:
            continue
        if what == "item" and int(index) not in short.products:
            continue
        keep.append(name)
    return keep


def _variables(
    ref: parser.Reference, draft: parser.Draft, wanted: list[str], short: Shortlist
) -> dict[str, str]:
    """물을 칸의 후보만 싣는다: 거래처 칸이 있을 때 거래처 후보, 품목 칸이 있을 때 품목 후보."""
    lists = ""
    if short.customers:
        found = [c for code in short.customers if (c := ref.customer(code))]
        rows = "\n".join(f"{c.code} {c.name}" for c in found)
        lists += f"거래처 후보(코드 이름):\n{rows}\n\n"
    codes = dict.fromkeys(code for line in short.products.values() for code in line)
    if codes:
        found_p = [p for code in codes if (p := ref.product(code))]
        rows = "\n".join(f"{p.code} {p.name} {p.spec} {p.unit}" for p in found_p)
        lists += f"품목 후보(코드 이름 규격 단위):\n{rows}\n\n"
    return {"text": draft.text, "lists": lists, "blanks": _blank_text(draft, wanted)}


def ask(draft: parser.Draft, skip: Iterable[str]) -> AiAsk | None:
    wanted = blanks(draft, skip)
    if not wanted:
        return None
    ref = reference.current()
    short = shortlist(ref, draft, wanted)
    wanted = _answerable(wanted, short)
    if not wanted:
        return None
    return AiAsk(PURPOSE, _variables(ref, draft, wanted, short), wanted)
