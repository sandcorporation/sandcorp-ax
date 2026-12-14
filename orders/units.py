"""단위 환산: 적힌 단위를 단가표 단위로. DB·AI·Django 를 모른다."""

from __future__ import annotations

from collections.abc import Callable

from orders.catalog import Reference
from orders.draft import Draft, Line, tidy

# (거래처 코드, 품목 코드, 말 단위) → 그 거래처가 정해 둔 (단위, 배수). 옛 초안만 쓴다 —
# 새 초안은 읽을 때 대조(`orders.check`)가 환산한다.
Recall = Callable[[str, str, str], tuple[str, float] | None]


def same_unit(a: str, b: str) -> bool:
    return a.casefold() == b.casefold()


def adds_half(unit: str) -> bool:
    """「반」은 배수가 아니라 더하기다 — 배우면 「10포 반」이 틀린다(#329)."""
    return "반" in unit


def _remembered(line: Line, draft: Draft | None, recall: Recall | None) -> tuple[str, float] | None:
    if recall is None or draft is None or not draft.customer.code:
        return None
    if not line.code or not line.unit_raw or adds_half(line.unit_raw):
        return None
    return recall(draft.customer.code, line.code, line.unit_raw)


def unit_issue(ref: Reference, line: Line, code: str | None) -> str:
    p = ref.product(code)
    if not p or not line.unit or same_unit(line.unit, p.unit):
        return ""
    return f"단가표 {p.unit}"


def apply_unit(
    ref: Reference, line: Line, draft: Draft | None = None, recall: Recall | None = None
) -> Line:
    p = ref.product(line.code)
    line.conversion = ""
    line.unit_flag = ""
    if not p or line.qty_raw is None:
        return line
    q, u = line.qty_raw, line.unit_raw
    memo = _remembered(line, draft, recall) if u and not same_unit(u, p.unit) else None
    if memo:
        unit, ratio = memo
        line.qty, line.unit = tidy(q * ratio), unit
        line.conversion = f"{tidy(q)}{u} → {line.qty}{unit} (이전에 정함)"
        return line
    if not u:
        line.qty, line.unit = q, p.unit
        line.unit_flag = f"단위 없음 — 단가표 단위({p.unit})로 채움"
    elif same_unit(u, p.unit):
        line.qty, line.unit = q, p.unit
    elif p.pack and same_unit(u, p.pack.piece):
        per = p.pack.per
        if q % per == 0:
            line.qty, line.unit = tidy(q / per), p.unit
            line.conversion = f"{tidy(q)}{u} → {line.qty}{p.unit} ({per}{u} 단위)"
        else:
            line.qty, line.unit = None, p.unit
            line.conversion = f"{tidy(q)}{u}는 {per}{u} 단위로 나눠지지 않음"
    else:
        line.qty, line.unit = q, u
        line.unit_flag = f"단가표 단위는 {p.unit} — 환산 확인"
    return line


def apply_memory(ref: Reference, draft: Draft, recall: Recall | None) -> Draft:
    """단위가 어긋난 줄 중 사람이 전에 정한 것은 그대로 채운다."""
    for line in draft.lines:
        if (
            line.code
            and line.qty_raw is not None
            and unit_issue(ref, line, line.code)
            and _remembered(line, draft, recall)
        ):
            apply_unit(ref, line, draft, recall)
    return draft
