"""주문 흐름이 AI 단계에 묻는 것: 파서가 비운 칸(거래처·품목·수량)과 기준 자료에 있는 후보.

묻기·한도·비용 기록은 틀(`intake.ai`)이 한다.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from sandcorp_kit.ai import prompts

from intake.flows import AiAsk
from orders import parser, reference

PURPOSE = "orders.fill"

prompts.default_prompt(
    PURPOSE,
    system=(
        "농자재 도매상의 주문 메시지에서 비어 있는 칸만 채운다. 거래처·품목은 주어진 목록의 "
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


def _variables(ref: parser.Reference, draft: parser.Draft, wanted: list[str]) -> dict[str, str]:
    """물을 칸에 필요한 목록만 싣는다: 거래처 칸이 있을 때만 거래처, 품목 칸이 있을 때만 품목."""
    lists = ""
    if "customer" in wanted:
        rows = "\n".join(f"{c.code} {c.name}" for c in ref.customers)
        lists += f"거래처 목록(코드 이름):\n{rows}\n\n"
    if any(w.startswith("item:") for w in wanted):
        rows = "\n".join(f"{p.code} {p.name} {p.spec} {p.unit}" for p in ref.products)
        lists += f"품목 목록(코드 이름 규격 단위):\n{rows}\n\n"
    return {"text": draft.text, "lists": lists, "blanks": _blank_text(draft, wanted)}


def ask(draft: parser.Draft, skip: Iterable[str]) -> AiAsk | None:
    wanted = blanks(draft, skip)
    if not wanted:
        return None
    return AiAsk(PURPOSE, _variables(reference.current(), draft, wanted), wanted)
