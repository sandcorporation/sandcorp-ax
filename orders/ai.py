"""주문 흐름이 AI 단계에 묻는 것: 파서가 비운 칸(거래처·품목·수량)과 기준 자료에 있는 후보,
그리고 거래처를 모르는 주문이면 글에 적힌 주문처(이름·전화·주소)와 근거 문장.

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
PARTY = "party"  # 장부에 없을 수 있는 주문처의 칸

THINKING = "off"
ANSWER_TOKENS = 512
"""주문 채우기의 출력 한도(#259). 짧은 JSON 추출이라 생각을 끈다(`THINKING`).

- 실제 답(claude-haiku-5-5, 주문처 칸 하나)은 485 출력 토큰 중 생각 327·답 158 — 생각을 끄면
  158 이고, 칸이 늘어도 줄마다 수십 토큰이라 512 면 세 배 넘게 남는다.
- 생각을 끈 호출이라 키트 `AI["THINKING_RESERVE"]` 는 더해지지 않는다(켜면 512 + 그 값이 나간다).
- 키트 `AI["MAX_TOKENS"]`(1024)는 판 params 에 `max_tokens` 가 없을 때만 쓰는 기본값이라
  닿지 않는다.
- 판은 첫 호출 때 DB 에 저장되어(`orders.fill@1`) 코드의 params 를 바꿔도 이미 있는 테넌트에는
  닿지 않는다. 그래서 `THINKING` 은 부를 때(`AiAsk.thinking`) 넘기고, 512 는 그 판과 같은 값이다.
"""

prompts.default_prompt(
    PURPOSE,
    system=(
        "농자재 도매상의 주문 메시지에서 비어 있는 칸만 채운다. 거래처·품목은 주어진 후보의 "
        "코드만 쓴다. 확실하지 않으면 null. 주문처를 물으면 party 에 메시지에 적힌 글자 그대로 "
        "이름·전화·주소를 옮기고, 그렇게 본 근거를 evidence 에 짧은 문장으로 쓴다."
    ),
    template=("메시지:\n{{ text }}\n\n{{ lists }}채울 칸:\n{{ blanks }}"),
    params={"max_tokens": ANSWER_TOKENS, "thinking": THINKING},
    output_schema={
        "type": "object",
        "properties": {
            "customer": {"type": ["string", "null"]},
            "party": {
                "type": ["object", "null"],
                "properties": {
                    "name": {"type": ["string", "null"]},
                    "phone": {"type": ["string", "null"]},
                    "address": {"type": ["string", "null"]},
                    "evidence": {"type": "array", "items": {"type": "string"}},
                },
            },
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
        if name == PARTY:
            rows.append("- 주문처(party): 메시지에 적힌 이름·전화·주소와 근거")
            continue
        what, _, index = name.partition(":")
        line = draft.lines[int(index)]
        said = line.item if what == "item" and line.item else line.raw
        rows.append(f"- {index}줄 {'품목' if what == 'item' else '수량'}: {said}")
    return "\n".join(rows)


def _party(answer: object, text: str) -> dict[str, Any]:
    """모델이 뽑은 주문처 칸 가운데 메시지에 실제로 있는 것만(지어낸 값은 버린다)."""
    if not isinstance(answer, dict):
        return {}
    plain, numbers = "".join(text.split()), re.sub(r"\D", "", text)
    found: dict[str, Any] = {}
    for key, limit in (("name", 100), ("phone", 32), ("address", 200)):
        value = answer.get(key)
        if not isinstance(value, str) or not value.strip():
            continue
        if key == "phone":
            digits = re.sub(r"\D", "", value)
            there = bool(digits) and digits in numbers
        else:
            there = "".join(value.split()) in plain
        if there:
            found[key] = value.strip()[:limit]
    evidence = answer.get("evidence")
    if found and isinstance(evidence, list):
        said = [s.strip()[:200] for s in evidence if isinstance(s, str) and s.strip()]
        if said:
            found["evidence"] = said[:3]
    return found


def _number(value: object) -> parser.Number | None:
    if isinstance(value, bool) or not isinstance(value, int | float) or value <= 0:
        return None
    return int(value) if float(value).is_integer() else float(value)


def candidates(
    ref: parser.Reference, wanted: list[str], answer: object, text: str = ""
) -> dict[str, Any]:
    """모델 답에서 물은 칸의, 기준 자료에 있는 값만 남긴다. 주문처는 메시지 `text` 에 있는 값만."""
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
    if PARTY in wanted and (party := _party(answer.get(PARTY), text)):
        found[PARTY] = party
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
        # 주소는 보이는 값일 뿐이라 점수에 넣지 않는다 — 동명 구분 역할의 칸만.
        scored = (
            (_score((c.name, c.base, c.contact, c.value(ref.twin_key)), query), c.code)
            for c in ref.customers
        )
        known = [code for code in draft.customer.candidates if ref.customer(code)]
        customers = list(dict.fromkeys([*known, *_top(scored, CUSTOMER_LIMIT)]))[:CUSTOMER_LIMIT]
    products: dict[int, list[str]] = {}
    for name in wanted:
        what, _, index = name.partition(":")
        if what != "item":
            continue
        line = draft.lines[int(index)]
        query = _grams(line.item or line.raw)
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
    # 거래처 칸이 비었고 같은 이름도 없으면 새 거래처일 수 있다 — 후보가 없어도 주문처를 묻는다.
    party = "customer" in wanted and not draft.customer.candidates
    wanted = _answerable(wanted, short) + ([PARTY] if party else [])
    if not wanted:
        return None
    return AiAsk(PURPOSE, _variables(ref, draft, wanted, short), wanted, THINKING)
