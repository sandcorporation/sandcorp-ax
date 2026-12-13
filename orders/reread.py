"""거래처를 골라 다시 읽기의 초안 손질: 앞 거래처에서 온 값을 비우고, 새로 읽은 줄을 합친다.

직원이 정한 칸(`Line.fixed`)과 뺀 줄(`Draft.removed`)은 덮지 않는다. 일감은 `intake_read` 에 있다.
"""

from __future__ import annotations

from collections.abc import Sequence

from orders import check, confirming
from orders.catalog import Reference
from orders.draft import MARK_PAST, Draft, Line, Question, Source, key_of
from orders.ledger import Row
from orders.models import Word

# ── 거래처 바꾸기 ────────────────────────────────────────────────────────────────────────


def pick_customer(ref: Reference, draft: Draft, code: str, rows: Sequence[Row]) -> None:
    """초안의 거래처를 `code` 로 바꾼다. 직원이 정한 수량은 그대로 둔다."""
    before = draft.customer.code
    kept = [(x, x.qty, x.unit, x.conversion) for x in draft.lines if "qty" in x.fixed]
    confirming.set_customer(ref, draft, code, rows)
    for line, qty, unit, conversion in kept:
        line.qty, line.unit, line.conversion = qty, unit, conversion
    forget(draft, before)


def forget(draft: Draft, before: str | None) -> None:
    """거래처가 `before` 에서 바뀌었으면, 앞 거래처의 말·지난 주문으로 채운 값을 비운다."""
    code = draft.customer.code or ""
    if (before or "") == code:
        return
    cited = [s.word for x in draft.lines for s in x.evidence.get("code", []) if s.word]
    theirs = set(
        Word.objects.filter(pk__in=cited)
        .exclude(customer__in=("", code))
        .values_list("pk", flat=True)
    )
    for line in draft.lines:
        _forget_line(line, theirs, code)


def _forget_line(line: Line, words: set[str], code: str) -> None:
    converted = "→" in line.conversion and not line.place_qtys
    foreign_unit = bool(
        converted
        and line.unit_raw
        and Word.objects.filter(
            kind=Word.Kind.UNIT, key=key_of(line.unit_raw), item=line.code or ""
        )
        .exclude(customer__in=("", code))
        .exists()
    )
    said = line.evidence.get("code", [])
    drop_code = bool(
        "code" not in line.fixed
        and line.code
        and (
            any(s.past or s.word in words for s in said)
            or line.marks.get("code", "").startswith(MARK_PAST)
        )
    )
    if drop_code:
        line.code, line.price, line.item_reason, line.item_cands = None, None, "", []
        line.marks.pop("code", None)
        line.evidence["code"] = [s for s in said if s.quote]
        line.questions = [q for q in line.questions if q.name != "code"]
        line.questions.append(Question("code", "어느 품목인가요?", [], "어느 것 말씀이세요?"))
    if "qty" in line.fixed:
        return
    if converted and (drop_code or foreign_unit):  # 적힌 그대로
        line.qty, line.conversion = line.qty_raw, ""
        line.unit = line.unit_raw if drop_code else None
        if not drop_code:
            line.unit_flag = f"「{line.unit_raw}」 단위를 확인"
    if line.evidence.get("as_before"):
        for question in line.questions:
            if question.name == "qty":
                question.options = []  # 앞 거래처의 지난 수량


# ── 합치기 ───────────────────────────────────────────────────────────────────────────────


def merge(draft: Draft, found: Draft, rows: Sequence[str]) -> None:
    """새로 읽은 `found` 의 줄을 `draft` 에 합친다. 줄 밖의 칸은 손대지 않는다.

    같은 줄은 순번이 아니라 원문 인용이 겹치는 것이다. 직원이 뺀 줄과 겹치거나 더한 줄과 코드가
    같은 새 줄은 버린다."""
    added = {x.code for x in draft.lines if "added" in x.fixed and x.code}
    new = [
        x
        for x in found.lines
        if x.code not in added and not any(_on(rows, x, gone) for gone in draft.removed)
    ]
    used: set[int] = set()

    def hits(old: Line) -> list[int]:
        return [i for i, x in enumerate(new) if i not in used and _same(rows, old, x)]

    # 직원이 정한 줄이 먼저 제 짝을 가져간다
    claimed: dict[int, Line] = {}
    for at, old in enumerate(draft.lines):
        if old.fixed and (mine := hits(old)):
            used.update(mine)
            claimed[at] = new[mine[0]]
    out: list[Line] = []
    for at, old in enumerate(draft.lines):
        if old.fixed:
            out.append(_carry(old, claimed[at]) if at in claimed else old)
        elif mine := hits(old):
            used.update(mine)
            for i in mine:
                if new[i].code == old.code:
                    new[i].dup_ok = old.dup_ok
                out.append(new[i])
        elif not any(_same(rows, old, x) or (old.code and x.code == old.code) for x in new) and (
            old.raw or old.code or old.qty is not None
        ):
            out.append(old)
    out += [x for i, x in enumerate(new) if i not in used]
    draft.lines = out
    draft.ref_past = any(x.evidence.get("as_before") for x in out)
    draft.mentioned_codes = list(dict.fromkeys(x.code for x in out if x.code))
    draft.mentioned_qtys = [str(x.qty) for x in out if x.qty is not None]
    draft.unused = check.leftover(draft, rows, [*found.unused, *draft.unused])


def _quoted(line: Line) -> list[Source]:
    return [s for s in line.evidence.get("code", []) if s.quote]


def _same(rows: Sequence[str], a: Line, b: Line) -> bool:
    mine, theirs = _quoted(a), _quoted(b)
    if mine and theirs:
        return any(check.same_place(rows, s, t) for s in mine for t in theirs)
    return bool(a.raw) and a.raw == b.raw


def _on(rows: Sequence[str], line: Line, gone: Source) -> bool:
    if not gone.line:
        return gone.quote == line.raw
    return any(check.same_place(rows, s, gone) for s in _quoted(line))


def _carry(old: Line, new: Line) -> Line:
    """새 줄에 직원이 정한 칸을 옮긴다. 품목을 직원 것으로 되돌리면 수량·단위도 함께 둔다 —
    새 수량은 다른 품목의 단위다."""
    other_item = "code" in old.fixed and new.code != old.code
    if "code" in old.fixed:
        new.code, new.price = old.code, old.price
        new.item_reason, new.item_cands = old.item_reason, old.item_cands
        _move(old, new, "code", ("code",))
    if "qty" in old.fixed or other_item:
        new.qty, new.unit, new.conversion = old.qty, old.unit, old.conversion
        new.unit_flag, new.qty_reason = old.unit_flag, old.qty_reason
        _move(old, new, "qty", ("qty", "unit"))
    new.dup_ok, new.fixed = old.dup_ok, old.fixed
    return new


def _move(old: Line, new: Line, name: str, evidence: tuple[str, ...]) -> None:
    """칸의 표시·물음·근거를 옛 줄의 것으로."""
    new.marks.pop(name, None)
    if name in old.marks:
        new.marks[name] = old.marks[name]
    new.questions = [q for q in new.questions if q.name != name]
    new.questions += [q for q in old.questions if q.name == name]
    for key in evidence:
        new.evidence.pop(key, None)
        if key in old.evidence:
            new.evidence[key] = old.evidence[key]
