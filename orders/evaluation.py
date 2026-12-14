"""평가 묶음(`orders/evals/`)을 읽고, 앱과 같은 흐름으로 읽혀 칸마다 판정한다.

주문·초안·배운 말은 남기지 않는다. 남는 것은 AI 기록과 원장의 비용뿐이다.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

from sandcorp_kit.ai.models import AiRun
from sandcorp_kit.core.principal import Principal

from orders import pipeline, reading
from orders.check import (
    MANY_SPEAKERS,
    Customer,
    Known,
    Product,
    Received,
    loose_lines,
    missed_lines,
)
from orders.context import customer_nicknames, master
from orders.draft import (
    MARK_AI,
    MARK_PAST,
    MARK_SENDER,
    MARK_USUAL,
    MISSED_LABEL,
    Draft,
    Line,
    key_of,
)
from orders.models import Word

DATA = Path(__file__).parent / "evals"
REFERENCE = DATA / "reference.json"
CASES = DATA / "cases.json"
HOLDOUT = DATA / "holdout.json"  # 프롬프트·대조를 고칠 때 열지 않는 예문

MODELS = ("claude-haiku-5-5", "claude-sonnet-5-5")
COST_CAP = Decimal(2)  # USD, 실행 하나

ASK = "물음"  # 기대 값: 묻는 것이 맞다
FIELDS = ("건", "종류", "거래처", "배송일", "넘길 일", "품목", "수량", "단위")
MARKS = (MARK_PAST, MARK_AI, MARK_USUAL, MARK_SENDER)


# ── 묶음 ─────────────────────────────────────────────────────────────────────────────────


@dataclass
class PastRow:
    """지난 주문의 줄(`context.LedgerRow`)."""

    id: str
    received_at: str
    customer_code: str | None
    code: str | None
    qty: int | float
    unit: str
    at: str = ""
    customer_name: str = ""
    status: str = "정상"


@dataclass(frozen=True)
class Case:
    id: str
    text: str
    expect: tuple[Mapping[str, Any], ...]
    holdout: bool = False
    sender: str = ""
    history: tuple[str, ...] = ()  # 같은 보낸 사람의 확인한 건이 간 거래처
    more: bool = False  # 품목을 더해 후보가 잘리게 한다
    tags: tuple[str, ...] = ()
    also: tuple[tuple[Mapping[str, Any], ...], ...] = ()  # 함께 맞는 기대 값


@dataclass(frozen=True)
class EvalSet:
    date: str  # 받은 날
    cases: tuple[Case, ...]
    rows: tuple[PastRow, ...]
    more_products: tuple[Product, ...]

    def pick(self, names: Sequence[str]) -> list[Case]:
        """`all` · `holdout`(`holdout.json`) · `open`(`cases.json`) · 예문 id. 비면 `open`."""
        by_id = {c.id: c for c in self.cases}
        groups = {
            "all": self.cases,
            "holdout": tuple(c for c in self.cases if c.holdout),
            "open": tuple(c for c in self.cases if not c.holdout),
        }
        chosen: dict[str, Case] = {}
        for name in names or ["open"]:
            if name not in groups and name not in by_id:
                raise ValueError(f"예문 없음: {name}")
            found = groups[name] if name in groups else (by_id[name],)
            if not found:
                raise ValueError(f"{name} 에 예문이 없다")
            chosen |= {c.id: c for c in found}
        return list(chosen.values())


def load() -> EvalSet:
    data = json.loads(CASES.read_text(encoding="utf-8"))
    rows = [
        PastRow(f"h{n}-{i}", order["date"], order["customer"], code, qty, unit)
        for n, order in enumerate(data["orders"], 1)
        for i, (code, qty, unit) in enumerate(order["lines"], 1)
    ]
    held = json.loads(HOLDOUT.read_text(encoding="utf-8"))["cases"]
    cases = tuple(
        Case(
            c["id"],
            c["text"],
            tuple(c["expect"]),
            holdout,
            c.get("sender", ""),
            tuple(c.get("history", ())),
            c.get("more", False),
            tuple(c.get("tags", ())),
            tuple(tuple(x) for x in c.get("also", ())),
        )
        for found, holdout in ((data["cases"], False), (held, True))
        for c in found
    )
    more = tuple(Product(**p) for p in data["more_products"])
    return EvalSet(data["received"]["date"], cases, tuple(rows), more)


def mismatch() -> list[str]:
    """문맥 테넌트의 기준 자료·단어지도가 묶음과 다른 곳."""
    data = json.loads(REFERENCE.read_text(encoding="utf-8"))
    customers, products = master()
    wanted_customers = {
        Customer(c["code"], c["name"], c.get("contact", ""), c.get("phone", ""))
        for c in data["customers"]
    }
    wanted_products = {
        Product(
            p["code"],
            p["name"],
            p.get("spec", ""),
            p["unit"],
            p.get("price"),
            (p.get("pack") or {}).get("per"),
            (p.get("pack") or {}).get("piece", ""),
        )
        for p in data["products"]
    }
    wanted_words = {
        (
            w["kind"],
            key_of(w["word"]),
            w["code"],
            w.get("customer", ""),
            w.get("item", ""),
            w.get("ratio"),
            w.get("source", Word.Source.STAFF.value),
        )
        for w in data["words"]
    } | {
        (Word.Kind.ITEM.value, key_of(a), p["code"], "", "", None, Word.Source.SHEET.value)
        for p in data["products"]
        for a in p.get("aliases", ())
    }
    words = set(
        Word.objects.filter(deleted=False).values_list(
            "kind", "key", "code", "customer", "item", "ratio", "source"
        )
    )
    checks = (
        ("거래처", set(customers), wanted_customers),
        ("품목", set(products), wanted_products),
        ("단어지도", words, wanted_words),
    )
    return [name for name, found, wanted in checks if found != wanted]


# ── 판정 ─────────────────────────────────────────────────────────────────────────────────


@dataclass
class Score:
    right: Counter[str] = field(default_factory=Counter)
    asked: Counter[str] = field(default_factory=Counter)
    silent: Counter[str] = field(default_factory=Counter)
    marked: Counter[str] = field(default_factory=Counter)  # 칸 → 표시된 값이 틀림
    by_mark: Counter[str] = field(default_factory=Counter)  # 표시 → 틀림
    wrong: list[str] = field(default_factory=list)
    asks: list[str] = field(default_factory=list)  # 값이 있어야 하는데 물은 칸

    def put(
        self,
        name: str,
        where: str,
        expected: object,
        got: object,
        *,
        mark: str = "",
        ai: object = None,
        why: str = "",
    ) -> None:
        """칸 하나. 빈 값은 물음이고, 틀린 값은 표시가 있으면 말없이 틀림에 넣지 않는다.
        `ai` 는 이 칸에 AI 가 낸 답(틀린 칸·물은 칸 목록에 보인다), `why` 는 물은 까닭."""
        if expected is None:  # 판정하지 않는 칸
            return
        empty = got is None or got == ""
        if empty:
            if expected != "":
                self.ask(name, where, expected, why, ai)
            return
        if expected == got:
            self.right[name] += 1
            return
        mark = next((m for m in MARKS if mark.startswith(m)), "")
        if mark:
            self.marked[name] += 1
            self.by_mark[mark] += 1
        else:
            self.silent[name] += 1
        shown = expected if expected != "" else "없음"
        tail = f" (표시: {mark})" if mark else ""
        self.wrong.append(f"{where} {name}: 기대 {shown} / 읽음 {got}{tail}{_by_ai(ai)}")

    def ask(self, name: str, where: str, expected: object, why: str, ai: object) -> None:
        self.asked[name] += 1
        if expected != ASK:
            self.asks.append(f"{where} {name}: {why or '까닭 없음'}{_by_ai(ai)}")

    def missed(self, name: str, where: str, expected: object, *, ai: object = None) -> None:
        """말없이 사라진 값."""
        self.silent[name] += 1
        self.wrong.append(f"{where} {name}: 기대 {expected} / 읽음 없음{_by_ai(ai)}")

    @property
    def total(self) -> int:
        counters = (self.right, self.asked, self.silent, self.marked)
        return sum(sum(c.values()) for c in counters)

    @property
    def ask_ratio(self) -> float:
        return sum(self.asked.values()) / self.total if self.total else 0.0


AI_SHOWN = 240  # 틀린 칸마다 보이는 AI 답의 길이


def _shown(value: object) -> str:
    text = json.dumps(value, ensure_ascii=False)
    return text if len(text) <= AI_SHOWN else text[:AI_SHOWN] + "…"


def _by_ai(ai: object) -> str:
    return "" if ai is None else f" · AI 답 {_shown(ai)}"


# 품목 줄 답에서 칸마다 이 칸을 정한 키.
_ROW_KEYS = {
    "품목": ("said", "spec", "word", "past", "code", "matches", "as_before", "question"),
    "수량": ("said", "qty", "places", "before_qty", "qty_question"),
    "단위": ("said", "qty", "unit"),
}


def _why_day(draft: Draft) -> str:
    asked = next((q for q in draft.questions if q.name == "delivery"), None)
    if asked is None:
        return "읽은 날 없음"
    if draft.date_flag:
        return f"원문 대조 실패 {draft.date_flag}"
    return f"날이 여럿: {', '.join(asked.options)}"


def _why_line(name: str, line: Line) -> str:
    if name == "품목":
        return line.item_reason
    if name == "수량":
        return line.qty_reason or line.unit_flag
    return line.unit_flag or line.qty_reason or line.item_reason


def _row_of(name: str, row: Mapping[str, Any] | None) -> object:
    if row is None:
        return None
    return {k: row[k] for k in _ROW_KEYS[name] if k in row}


def _said_in(said: str, text: str) -> bool:
    a, b = key_of(said), key_of(text)
    return bool(a and b) and a in b


def _match(said: str, code: str, lines: list[Line]) -> Line | None:
    """그 말의 품목 줄(코드까지 같은 것 먼저), 없으면 코드가 같은 줄."""
    near = [x for x in lines if _said_in(said, x.raw) or _said_in(x.raw, said)]
    same = [x for x in near if x.code == code]
    return next(iter(same or near or [x for x in lines if x.code == code]), None)


def _lines(
    score: Score,
    where: str,
    expected: Mapping[str, Any],
    draft: Draft | None,
    unused: Sequence[str],
    answer: Mapping[str, Any] | None = None,
) -> None:
    if expected.get("kind") == "inquiry":  # 문의는 주문 줄을 판정하지 않는다
        return
    left = list(draft.lines) if draft else []
    rows = list((answer or {}).get("lines") or ())

    def row_of(line: Line) -> Mapping[str, Any] | None:  # 초안의 줄은 답의 줄과 차례가 같다
        at = next((i for i, x in enumerate(draft.lines if draft else ()) if x is line), None)
        return rows[at] if at is not None and at < len(rows) else None

    for said, code, qty, unit in expected.get("lines", ()):
        line = _match(said, code, left)
        if line is None:
            # 안 쓴 원문에 남았으면 직원이 보고 채운다. 「인사」나 다른 인용에 묻히면 사라진다.
            got = {"lines": rows, "unused": (answer or {}).get("unused")} if answer else None
            if any(_said_in(said, text) for text in unused):
                at = f"{where} 「{said}」"
                score.ask("품목", at, code, "줄이 없고 쓰이지 않은 원문에 남음", got)
            else:
                score.missed("품목", where, f"{said} {code}", ai=got)
            continue
        left.remove(line)
        at = f"{where} 「{said}」"
        row = row_of(line)
        for name, want, got_value in (
            ("품목", code, line.code),
            ("수량", qty, line.qty),
            ("단위", unit, line.unit),
        ):
            score.put(
                name,
                at,
                want,
                got_value,
                mark=line.marks.get("code", "") if name == "품목" else "",
                ai=_row_of(name, row),
                why=_why_line(name, line),
            )
    for line in left:
        at = f"{where} 「{line.raw}」"
        score.put(
            "품목",
            at,
            "",
            line.code,
            mark=line.marks.get("code", ""),
            ai=_row_of("품목", row_of(line)),
        )


def judge(
    score: Score,
    case: Case,
    drafts: Sequence[Draft],
    answers: Sequence[tuple[Mapping[str, Any], Mapping[str, Any] | None]] = (),
    known: Known | None = None,
) -> None:
    """예문 하나의 초안을 기대 값과 견준다. 건은 차례로 맞춘다. `answers` 는 초안과 짝인
    (건 읽기의 건, 품목 답)이고, 있으면 틀린 칸에 그 칸의 AI 답을 붙인다. `known` 은 앱이 빠진 건을
    볼 때 쓰는 거래처·품목이다. 초안 수가 `also` 의 건 수와 같으면 그 기대 값과 견준다."""
    expect = next((x for x in case.also if len(x) == len(drafts)), case.expect)
    # 여러 사람이 섞였다고 막은 건은 모자란 건·줄을 직원이 보고 나눈다 — 말없이 틀림이 아니다.
    blocked = [d for d in drafts if d.customer.reason == MANY_SPEAKERS]
    # 빠진 건일 수 있다고 묶음을 세운 글(#458)의 모자란 건도 그렇다.
    why = MANY_SPEAKERS if blocked else ""
    if not why and missed_lines(case.text, drafts, known or Known()):
        why = MISSED_LABEL
    if why and len(drafts) < len(expect):
        score.ask("건", case.id, len(expect), why, None)
    else:
        score.put("건", case.id, len(expect), len(drafts))
    loose = [u.text for u in loose_lines(case.text, drafts)]
    loose += [line.raw for d in blocked for line in d.lines]
    for n, expected in enumerate(expect):
        where = f"[{case.id}] 건{n + 1}"
        draft = drafts[n] if n < len(drafts) else None
        if draft is None:
            _lines(score, where, expected, None, loose)
            continue
        said, rows = answers[n] if n < len(answers) else ({}, None)
        has = n < len(answers)

        def ai(*keys: str, said: Mapping[str, Any] = said, has: bool = has) -> object:
            return {k: said.get(k) for k in keys} if has else None

        kind = expected.get("kind", "order")
        score.put("종류", where, kind, draft.kind, ai=ai("kind"))
        if kind != "other":
            score.put(
                "거래처",
                where,
                expected["customer"],
                draft.customer.code,
                mark=draft.marks.get("customer", ""),
                ai=ai("customer", "party"),
                why=draft.customer.reason,
            )
            score.put(
                "배송일",
                where,
                expected["delivery"],
                draft.delivery_date,
                ai=ai("date", "delivery"),
                why=_why_day(draft),
            )
        if handoffs := expected.get("handoffs"):
            got = {h.to for h in draft.handoffs}
            if set(handoffs) <= got:
                score.right["넘길 일"] += 1
            else:
                score.missed("넘길 일", where, ", ".join(handoffs), ai=ai("handoffs"))
        _lines(
            score,
            where,
            expected,
            draft,
            [u.text for u in draft.unused if u.why != "인사"],
            rows,
        )
    for n, draft in enumerate(drafts[len(expect) :], len(expect) + 1):
        found = answers[n - 1][1] if n - 1 < len(answers) else None
        _lines(score, f"[{case.id}] 건{n}", {}, draft, (), found)


# ── 실행 ─────────────────────────────────────────────────────────────────────────────────


@dataclass
class CostMeter:
    """다음 호출의 최대 비용까지 더해 `cap` 을 넘으면 부르지 않는다."""

    cap: Decimal = COST_CAP
    spent: Decimal = Decimal(0)
    ms: int = 0

    def allow(self, ceiling: Decimal) -> bool:
        return self.spent + ceiling <= self.cap

    def add(self, run: AiRun) -> None:
        self.spent += run.cost_usd or Decimal(0)
        self.ms += run.latency_ms or 0


@dataclass
class Report:
    model: str
    chosen: int
    score: Score = field(default_factory=Score)
    costs: list[Decimal] = field(default_factory=list)  # 끝까지 부른 예문마다
    times: list[int] = field(default_factory=list)  # ms
    failures: list[str] = field(default_factory=list)
    details: list[str] = field(default_factory=list)  # `failures` 와 짝 — 걸린 검사·자리·답
    spent: Decimal = Decimal(0)
    stopped: str = ""  # 다 돌기 전에 멈춘 까닭


def _trails(
    case: str, model: str, keys: Mapping[str, str], meter: CostMeter
) -> Callable[[str], reading.Trail]:
    return lambda call: reading.Trail(
        input_ref=f"eval:{case}",
        purpose=f"orders.eval.{model}",
        prompt_key=keys[call],
        meter=meter,
    )


def run(
    principal: Principal,
    evalset: EvalSet,
    cases: Sequence[Case],
    model: str,
    rules: Mapping[str, str],
    *,
    cap: Decimal = COST_CAP,
) -> Report:
    """문맥 테넌트의 기준 자료로 `cases` 를 읽고 판정한다. 프롬프트·용도는 평가 전용이다."""
    keys = reading.trial_prompts(rules)
    meter = CostMeter(cap)
    report = Report(model, len(cases))
    customers, products = master()
    nicknames = customer_nicknames()
    for case in cases:
        spent, ms = meter.spent, meter.ms
        sources = pipeline.Sources(
            customers,
            (*products, *(evalset.more_products if case.more else ())),
            evalset.rows,
        )
        bundle = pipeline.read_bundle(
            principal,
            case.text,
            received=Received(date=evalset.date, sender=case.sender),
            sources=sources,
            sender_codes=case.history,
            trail=_trails(case.id, model, keys, meter),
        )
        report.spent = meter.spent
        if bundle.capped:
            report.stopped = f"비용 상한 ${cap}"
            break
        if reading.LIMITED in bundle.failures:
            report.stopped = reading.LIMITED
            break
        report.costs.append(meter.spent - spent)
        report.times.append(meter.ms - ms)
        report.failures += [f"[{case.id}] {why}" for why in bundle.failures]
        report.details += bundle.details
        if bundle.drafts:  # 건 읽기가 실패하면 판정하지 않는다
            known = Known(sources.customers, sources.products, nicknames=nicknames)
            judge(report.score, case, bundle.drafts, bundle.answers, known)
    return report


def render(report: Report) -> str:
    score = report.score
    done = len(report.costs)
    out = [
        f"모형 {report.model} · 예문 {done}/{report.chosen}",
        "칸: 맞음 · 물음 · 말없이 틀림 · 표시된 값이 틀림",
        *(
            f"  {name}: {score.right[name]} · {score.asked[name]} · "
            f"{score.silent[name]} · {score.marked[name]}"
            for name in FIELDS
        ),
        "표시된 값이 틀림: " + " · ".join(f"{m} {score.by_mark[m]}" for m in MARKS),
        f"말없이 틀림: {sum(score.silent.values())}",
        f"묻는 비율: {score.ask_ratio:.1%}",
        f"비용: 합 ${report.spent:.4f}"
        + (f" · 글 하나 ${sum(report.costs) / done:.6f}" if done else ""),
    ]
    if done:
        out.append(
            f"시간: 글 하나 평균 {sum(report.times) / done / 1000:.1f}초 · "
            f"가장 긴 {max(report.times) / 1000:.1f}초"
        )
    if score.wrong:
        out += ["틀린 칸:", *(f"  {line}" for line in score.wrong)]
    if score.asks:
        out += ["물은 칸:", *(f"  {line}" for line in score.asks)]
    if report.failures:
        out.append("읽기 실패:")
        for n, line in enumerate(report.failures):
            detail = report.details[n] if n < len(report.details) else ""
            out.append(f"  {line}" + (f" — {detail}" if detail else ""))
    if report.stopped:
        out.append(f"멈춤: {report.stopped} — 위는 그때까지의 결과다")
    return "\n".join(out)
