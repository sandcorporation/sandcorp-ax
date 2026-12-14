"""초안의 자료형: 건(`Draft`)과 품목 줄(`Line`). DB·AI·Django 를 모른다.

칸 이름은 저장된 옛 초안(`questions` 칸이 없는 dict)과 같고, 새 칸은 모두 기본값이 있다 —
옛 초안도 이 자료형으로 열리고, 모르는 칸은 버려 뒤 판이 저장한 초안도 열린다.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass, field, fields, replace
from typing import Any, Literal

Kind = Literal["order", "change", "cancel", "inquiry", "other"]
type Number = int | float

KIND_LABEL: dict[str, str] = {
    "order": "새 주문",
    "change": "기존 주문 변경",
    "cancel": "기존 주문 취소",
    "inquiry": "기존 주문 확인 요청",
    "other": "주문 아님",
}

DATE_GUESSED = "날짜 말이 없어 다음날로 채움"

# 값의 표시(`marks`). 「지난 주문」은 뒤에 날짜가 붙는다.
MARK_PAST = "지난 주문"
MARK_AI = "AI가 이음"
MARK_USUAL = "쓰던 말"
MARK_SENDER = "보낸 사람"

GREETING = "인사"  # 쓰이지 않은 원문 가운데 이 까닭만 Slack 확인을 막지 않는다
UNUSED_LABEL = "쓰이지 않은 원문"
# 저장된 옛 초안의 `warnings` 머리 — 막지 않고 알리는 말. 카드를 안 보는 확인 길은 이 건을 뺀다
MAYBE_ITEM = "품목일 수 있음: "


def tidy(value: Number) -> Number:
    """정수로 떨어지는 값은 int 로(시제품의 JS 수와 같은 글자로 보이게)."""
    return int(value) if float(value).is_integer() else value


def as_float(value: object) -> float:
    """빈 값은 0, 수가 아닌 글은 nan."""
    if isinstance(value, bool) or value is None or value == "":
        return 0.0
    try:
        return float(str(value))
    except ValueError:
        return float("nan")


def number(value: object) -> Number:
    """Decimal·문자열 수 → 장부의 수(정수면 int)."""
    return tidy(as_float(value))


def key_of(word: str) -> str:
    """맞춰 보는 꼴: 띄어쓰기와 대소문자를 접는다."""
    return "".join(word.split()).casefold()


@dataclass
class Source:
    """값의 근거 하나: 원문의 {줄 번호, 인용}, 단어지도의 줄, 지난 주문의 줄 가운데 하나."""

    line: int = 0  # 원문 줄 번호(1부터)
    quote: str = ""
    word: str = ""  # 단어지도 줄 id
    past: str = ""  # 지난 주문(장부) 줄 id


@dataclass
class Question:
    """칸 하나의 물음: 직원에게 물을 문구, 고를 값, 고객에게 되물을 문안."""

    name: str  # 칸: customer · code · qty · delivery · before_qty
    text: str
    options: list[str] = field(default_factory=list)
    reply: str = ""


@dataclass
class Unused:
    """값이 되지 않은 원문 조각과 그 까닭(인사 · 정정됨 · 취소됨 · 모름 · 없음)."""

    line: int
    text: str
    why: str = ""


@dataclass
class Place:
    """곳별 수량 한 곳."""

    place: str
    qty: Number | None = None


@dataclass
class Party:
    """글에 적힌 주문처."""

    name: str = ""
    phone: str = ""
    address: str = ""


@dataclass
class CustomerPick:
    code: str | None = None
    candidates: list[str] = field(default_factory=list)
    reason: str = ""
    warn: str = ""


@dataclass
class Line:
    raw: str = ""  # 이 품목의 인용
    line_text: str = ""  # 인용이 든 글 줄 전체 — 확인하면 「받은 품목 글」
    item: str = ""  # 적힌 말
    code: str | None = None
    item_cands: list[str] = field(default_factory=list)
    item_reason: str = ""
    qty_raw: Number | None = None
    unit_raw: str | None = None
    qty: Number | None = None
    unit: str | None = None
    unit_flag: str = ""
    conversion: str = ""
    price: Number | None = None
    qty_reason: str = ""
    from_qty: str = ""
    dup_ok: list[str] = field(default_factory=list)
    places: int = 1
    spec: str = ""  # 적힌 규격
    marks: dict[str, str] = field(default_factory=dict)  # 칸 → 표시
    evidence: dict[str, list[Source]] = field(default_factory=dict)  # 칸 → 근거
    questions: list[Question] = field(default_factory=list)
    place_qtys: list[Place] = field(default_factory=list)
    fixed: list[str] = field(default_factory=list)  # 직원이 정한 것: code · qty(단위 포함) · added


@dataclass
class PastOrder:
    id: str
    code: str
    qty: Number
    unit: str
    date: str
    summary: str


@dataclass
class Link:
    id: str
    summary: str
    code: str | None
    by: str


@dataclass
class Handoff:
    to: str
    reason: str


@dataclass
class UnitMemo:
    unit: str
    ratio: Number


@dataclass
class Consult:
    needed: bool = False
    reason: str = ""


@dataclass
class Ask:
    """옛 초안의 물음(배송일·곳·나누기). 답 전까지 확인을 막는다. 새 읽기는 `questions` 를 쓴다."""

    kind: str
    words: list[str]  # 글에 적힌 말 — 화면과 Slack 에 그대로
    options: list[str]
    answer: str = ""  # 배송일 물음은 `delivery_date` 가 답이다

    @property
    def choices(self) -> list[tuple[str, str]]:
        """(고를 값, 그 값을 말한 말)."""
        return list(zip(self.options, self.words, strict=False))

    @property
    def unread(self) -> list[str]:
        """고를 값으로 못 읽은 말."""
        return self.words[len(self.options) :]


@dataclass
class Draft:
    original: str = ""
    text: str = ""
    sender: str = ""
    at: str = ""
    date: str = ""  # 받은 날 — 「내일」의 기준
    kind: Kind = "order"
    kind_reason: str = ""
    customer: CustomerPick = field(default_factory=CustomerPick)
    lines: list[Line] = field(default_factory=list)
    removed: list[Source] = field(default_factory=list)  # 직원이 뺀 줄의 인용
    delivery_date: str = ""
    date_flag: str = ""
    note: str = ""
    ref_past: bool = False
    past_orders: list[PastOrder] = field(default_factory=list)
    mentioned_codes: list[str] = field(default_factory=list)
    mentioned_qtys: list[str] = field(default_factory=list)
    links: list[Link] = field(default_factory=list)
    selected_links: list[str] = field(default_factory=list)
    link_note: str = ""
    dup_warn: list[str] = field(default_factory=list)
    consult: Consult = field(default_factory=Consult)
    photo: bool = False
    handoffs: list[Handoff] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    source: str = "카톡"
    more: bool = False
    unit_memory: dict[str, UnitMemo] = field(default_factory=dict)
    asks: list[Ask] | None = None
    party: Party = field(default_factory=Party)
    span: list[int] = field(default_factory=list)  # 건의 첫 줄·끝 줄(1부터)
    speakers: list[Source] = field(default_factory=list)  # AI 가 낸 말한 사람
    marks: dict[str, str] = field(default_factory=dict)
    evidence: dict[str, list[Source]] = field(default_factory=dict)
    questions: list[Question] = field(default_factory=list)
    unused: list[Unused] = field(default_factory=list)
    legacy: bool = False  # 저장 dict 에 `questions` 칸이 없던 옛 초안

    @property
    def date_ask(self) -> Ask | None:
        return next((a for a in self.asks or () if a.kind == "date"), None)

    @property
    def split_ask(self) -> Ask | None:
        return next((a for a in self.asks or () if a.kind == "split"), None)

    @property
    def places_ask(self) -> Ask | None:
        return next((a for a in self.asks or () if a.kind == "places"), None)

    def times(self, line: Line) -> int:
        """칸의 수량이 곱해지는 곳 수 — 「곳마다」를 고른 건의 그 줄만 1 보다 크다."""
        ask = self.places_ask
        return line.places if ask and ask.answer == "each" else 1

    @property
    def each_results(self) -> list[tuple[Line, Number]]:
        """「곳마다」를 고를 때 줄마다 나갈 수량."""
        if not (ask := self.places_ask):
            return []
        picked = replace(self, asks=[replace(ask, answer="each")])
        return [
            (x, tidy(round(as_float(x.qty) * picked.times(x), 3)))
            for x in self.lines
            if x.qty is not None
        ]

    @property
    def date_guessed(self) -> bool:
        """글에 날짜 말이 없어 저절로 채운 배송일. 새 주문에만 쓴다(#372)."""
        return self.date_flag == DATE_GUESSED


MISSED_LABEL = "빠진 건이 있을 수 있음"


def screen_marks(draft: Draft) -> list[str]:
    """Slack 에서 바로 확인하지 못하는 까닭: 표시된 값과 인사가 아닌 쓰이지 않은 원문(#442)."""
    marks = [*draft.marks.values(), *(m for line in draft.lines for m in line.marks.values())]
    out = list(dict.fromkeys(marks))
    if any(u.why != GREETING for u in draft.unused):
        out.append(UNUSED_LABEL)
    return out


def unpicked_item(line: Line) -> bool:
    """품목 물음이 남은 줄 — 읽기가 어느 품목인지 정하지 못했다."""
    return not line.code and any(q.name == "code" for q in line.questions)


def unmark(target: Draft | Line, name: str) -> None:
    """사람이 고친 칸: 표시·물음·지난 주문과 단어지도 근거를 거둔다. 원문 인용은 남는다."""
    target.marks.pop(name, None)
    target.questions = [q for q in target.questions if q.name != name]
    if found := [s for s in target.evidence.get(name, []) if s.quote]:
        target.evidence[name] = found
    else:
        target.evidence.pop(name, None)


def draft_to_dict(draft: Draft) -> dict[str, Any]:
    """옛 초안은 `questions` 칸 없이 — 다시 열어도 옛 초안이다."""
    data = asdict(draft)
    if data.pop("legacy"):
        del data["questions"]
    return data


def _known[T](cls: type[T], data: Mapping[str, Any]) -> T:
    """모르는 칸은 버린다."""
    names = {f.name for f in fields(cls)}  # type: ignore[arg-type]
    return cls(**{k: v for k, v in data.items() if k in names})


def _each[T](cls: type[T], data: object) -> list[T]:
    return [_known(cls, x) for x in data] if isinstance(data, list) else []


def _evidence(data: object) -> dict[str, list[Source]]:
    found = data if isinstance(data, Mapping) else {}
    return {name: _each(Source, rows) for name, rows in found.items()}


def _line(data: Mapping[str, Any]) -> Line:
    d = dict(data)
    d["evidence"] = _evidence(d.get("evidence"))
    d["questions"] = _each(Question, d.get("questions"))
    d["place_qtys"] = _each(Place, d.get("place_qtys"))
    return _known(Line, d)


def draft_from_dict(data: Mapping[str, Any]) -> Draft:
    d = dict(data)
    d["legacy"] = "questions" not in d
    d["customer"] = _known(CustomerPick, d.get("customer") or {})
    d["lines"] = [_line(x) for x in d.get("lines") or []]
    d["removed"] = _each(Source, d.get("removed"))
    d["speakers"] = _each(Source, d.get("speakers"))
    for name, cls in (
        ("past_orders", PastOrder),
        ("links", Link),
        ("handoffs", Handoff),
        ("questions", Question),
        ("unused", Unused),
    ):
        d[name] = _each(cls, d.get(name))
    d["consult"] = _known(Consult, d.get("consult") or {})
    d["party"] = _known(Party, d.get("party") or {})
    d["evidence"] = _evidence(d.get("evidence"))
    d["unit_memory"] = {k: _known(UnitMemo, v) for k, v in (d.get("unit_memory") or {}).items()}
    if d.get("asks") is not None:
        d["asks"] = _each(Ask, d["asks"])
    return _known(Draft, d)
