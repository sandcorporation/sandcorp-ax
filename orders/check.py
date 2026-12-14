"""대조: AI 가 읽은 답과 근거 자료로 초안을 낸다. DB 와 AI 를 모르는 순수 함수다.

글의 뜻은 여기서 읽지 않는다. 읽은 값이 인용·기준 자료·지난 주문·단어지도로 뒷받침되는지만 보고,
채움(값)·표시(`marks`)·물음(`questions`) 가운데 하나를 낸다. 단어지도에서 찾은 결과는 인자
(`Known.words`·`unit_words`·`customer_words`)로 받는다.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Collection, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from itertools import groupby
from typing import TYPE_CHECKING, Any, get_args

from orders import amounts, speakers
from orders.draft import (
    DATE_GUESSED,
    GREETING,
    MARK_AI,
    MARK_PAST,
    MARK_SENDER,
    MARK_USUAL,
    Consult,
    CustomerPick,
    Draft,
    Handoff,
    Kind,
    Line,
    Number,
    Place,
    Question,
    Source,
    Unused,
    key_of,
)

if TYPE_CHECKING:
    from orders.wordmap import Found, Hit

DATE_REACH = 60  # 배송일은 받은 날부터 이 날 수 안
QTY_LIMIT = 1_000_000_000  # 저장 칸(12자리, 소수 3)에 담기는 수량
MANY_SPEAKERS = "말한 사람이나 거래처가 둘 이상"
_DATE_UNDONE = ("정정됨", "취소됨")  # 이 까닭이 붙은 날짜 말은 고른 날과 견주지 않는다


# ── 근거 자료 ────────────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Customer:
    code: str
    name: str
    contact: str = ""
    phone: str = ""


@dataclass(frozen=True)
class Product:
    code: str
    name: str
    spec: str = ""
    unit: str = ""
    price: int | None = None
    pack_per: int | None = None
    pack_piece: str = ""


@dataclass(frozen=True)
class Bought:
    """그 거래처가 전에 산 품목 하나."""

    code: str
    times: int
    last: str  # YYYY-MM-DD
    qty: Number | None  # 흔한 수량
    unit: str
    row: str  # 마지막으로 산 장부 줄 id


@dataclass(frozen=True)
class PastLine:
    row: str
    code: str
    qty: Number | None
    unit: str


@dataclass(frozen=True)
class PastOrder:
    date: str
    lines: tuple[PastLine, ...]


@dataclass(frozen=True)
class SaidWord:
    """그 거래처가 쓰는 말 한 줄."""

    id: str
    word: str
    code: str


@dataclass(frozen=True)
class Context:
    """한 거래처의 맥락. 고객 이름·전화·주소, 받은 글, 비고, 단가는 담는 칸이 없다."""

    bought: tuple[Bought, ...] = ()  # 최근에 산 것부터
    recent: tuple[PastOrder, ...] = ()
    words: tuple[SaidWord, ...] = ()


@dataclass(frozen=True)
class Known:
    """건 하나를 대조할 근거 자료."""

    customers: tuple[Customer, ...] = ()
    products: tuple[Product, ...] = ()
    shown: tuple[str, ...] = ()  # AI 에 보인 품목 후보
    cut: bool = False  # 후보를 잘랐다
    context: Context = field(default_factory=Context)
    words: Mapping[str, Found] = field(default_factory=dict)  # 적힌 말(key_of) → 찾은 품목
    unit_words: Mapping[tuple[str, str], Found] = field(default_factory=dict)  # (말 단위, 코드)
    customer_words: Mapping[str, Found] = field(default_factory=dict)  # 부른 말 → 거래처
    nicknames: tuple[tuple[str, str], ...] = ()  # 거래처를 부르는 말 모두: (key_of, 코드)
    sender_codes: tuple[str, ...] = ()  # 같은 보낸 사람의 확인한 건이 간 거래처
    skip: frozenset[str] = frozenset()  # 「AI가 하지 않는 일」: customer · item · qty


@dataclass(frozen=True)
class Received:
    """접수한 것 — 대화에 머리줄이 없으면 이 값을 쓴다."""

    date: str
    at: str = ""
    sender: str = ""
    source: str = "카톡"


def lines_of(text: str) -> list[str]:
    """줄 번호(1부터)의 기준. 읽기에 보내는 글과 같은 나눔이다."""
    return text.replace("\r", "").split("\n")


# ── 인용 ─────────────────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class _Quote:
    line: int
    quote: str

    def whole_number(self, rows: Sequence[str]) -> bool:
        """수의 가운데를 자르지 않은 자리가 있는가."""
        text = rows[self.line - 1]
        return any(not amounts.cuts_number(text, s, e) for s, e in self.spans(rows))

    def starts_word(self, rows: Sequence[str]) -> bool:
        """낱말 가운데(「찰보리」의 「보리」)가 아닌 자리가 있는가."""
        text = rows[self.line - 1]
        return any(not (s and text[s - 1].isalpha()) for s, _ in self.spans(rows))

    def source(self) -> Source:
        return Source(self.line, self.quote)

    def spans(self, rows: Sequence[str]) -> Iterator[tuple[int, int]]:
        at = rows[self.line - 1].find(self.quote)
        while at >= 0:
            yield at, at + len(self.quote)
            at = rows[self.line - 1].find(self.quote, at + 1)


def _quote(data: object, rows: Sequence[str], span: tuple[int, int] | None = None) -> _Quote | None:
    """원문에 실제로 있는 인용만. `span` 을 주면 그 줄 범위 안이어야 한다."""
    if not isinstance(data, Mapping):
        return None
    line, quote = data.get("line"), data.get("quote")
    if not isinstance(line, int) or not isinstance(quote, str) or not quote.strip():
        return None
    low, high = span or (1, len(rows))
    if not low <= line <= min(high, len(rows)) or quote not in rows[line - 1]:
        return None
    return _Quote(line, quote)


def _unbacked(data: object) -> bool:
    """근거의 줄이나 글자를 비워 온 칸."""
    return isinstance(data, Mapping) and (data.get("line") is None or data.get("quote") is None)


def _half_backed(data: object) -> bool:
    """줄과 글자 가운데 하나만 적은 근거 — 둘 다 비었으면 적힌 것이 없다는 답이다."""
    return isinstance(data, Mapping) and (data.get("line") is None) != (data.get("quote") is None)


def _cites(data: object) -> bool:
    """인용을 적어 온 근거."""
    return isinstance(data, Mapping) and bool(str(data.get("quote") or "").strip())


def span_of(case: Mapping[str, Any], rows: Sequence[str]) -> tuple[int, int]:
    """건의 첫 줄·끝 줄(1부터) — 글의 줄 안으로 맞춘다."""
    first = min(max(int(case.get("first") or 1), 1), len(rows))
    return first, min(max(int(case.get("last") or len(rows)), first), len(rows))


# ── 단위 ─────────────────────────────────────────────────────────────────────────────────

_SPELLINGS = {"포대": "포", "봉지": "봉", "상자": "박스"}  # 같은 단위의 다른 표기


def _unit_key(unit: str) -> str:
    key = key_of(unit)
    return _SPELLINGS.get(key, key)


def _same_unit(unit: str) -> str:
    """표기가 달라도 같은 단위면 같은 값(「포대」=「포」, 「키로」=「kg」)."""
    return _unit_key(amounts.measure_name(amounts.plain(unit)))


def _unit_after(tail: str, units: Collection[str]) -> str:
    """수 뒤의 말이 시작하는 단위. 기준 자료의 단위와 무게·부피 이름만 본다."""
    known = {*units, *_SPELLINGS, *amounts.MEASURE_NAMES, *amounts.MEASURE_NAMES.values()}
    return max((u for u in known if u and tail.startswith(u)), key=len, default="")


@dataclass(frozen=True)
class _Amount:
    qty: Number | None = None
    unit: str | None = None
    conversion: str = ""
    issue: str = ""  # 단위를 정하지 못한 까닭


def _convert(qty: Number, said: str, p: Product, known: Known) -> _Amount:
    """적힌 단위의 수량 → 단가표 단위."""
    if not said or _unit_key(said) == _unit_key(p.unit):
        return _Amount(qty, p.unit)
    if p.pack_per and _unit_key(said) == _unit_key(p.pack_piece):
        if qty % p.pack_per:
            return _Amount(issue=f"{said} {qty} — {p.unit} 묶음({p.pack_per})으로 안 나뉨")
        whole = amounts.number(qty / p.pack_per)
        return _Amount(whole, p.unit, f"{qty}{said} → {whole}{p.unit}")
    found = known.unit_words.get((key_of(said), p.code))
    hits = (found.own or found.common) if found else ()
    ratios = {(h.code, h.ratio) for h in hits}
    if len(ratios) == 1:
        unit, ratio = ratios.pop()
        if ratio and _unit_key(unit) == _unit_key(p.unit):
            whole = amounts.number(qty * ratio)
            return _Amount(whole, p.unit, f"{qty}{said} → {whole}{p.unit}")
    return _Amount(issue=f"「{said}」를 {p.unit}(으)로 바꾸는 법을 모름")


def _open_unit(said: str, candidates: Collection[str], known: Known) -> str:
    """품목을 못 정한 줄에 적힌 단위를 단가표 단위로 볼 수 있는가. 볼 수 있으면 "".

    후보(없으면 전 품목) 가운데 그 단위로 파는 것이 없으면 "unknown" — 환산을 몰라 그 수가 단가표
    단위로 몇인지 알 수 없다(「한 가마니」, 낱개 「40병」). 파는 것이 있지만 후보의 단위가 갈리고
    그 말이 낱개를 세는 말(묶음의 낱개, 규격 속의 「500개」)이기도 하면 "unit"(수는 남는다)."""
    key = _unit_key(said)
    pool = [p for p in known.products if p.code in candidates] or known.products
    units = {_unit_key(p.unit) for p in pool}
    if not key or units == {key}:
        return ""
    if key not in units:
        return "unknown"
    counts = any(
        _unit_key(p.pack_piece) == key or key in {_unit_key(u) for _, u in amounts.measures(p.spec)}
        for p in known.products
    )
    return "unit" if counts else ""


# ── 거래처 ───────────────────────────────────────────────────────────────────────────────

_HONORIFICS = ("사장님", "사장", "님", "씨")


def _names(word: str) -> set[str]:
    key = key_of(word)
    bare = next((key.removesuffix(h) for h in _HONORIFICS if key.endswith(h)), key)
    return {k for k in (key, bare) if k}


def _store_names(known: Known) -> dict[str, set[str]]:
    """상호(`key_of`) → 거래처."""
    names: dict[str, set[str]] = {}
    for c in known.customers:
        for word in (c.name, c.name.split("(")[0]):
            if len(key := key_of(word)) > 1:
                names.setdefault(key, set()).add(c.code)
    return names


def _within(span: tuple[int, int], found: Sequence[tuple[int, int, str]]) -> bool:
    """그 자리가 더 긴 상호 안에 있는가 — 붙여 쓴 꼴(「푸른마트 2호점장」)도 본다."""
    start, end = span
    return any(a <= start and end <= b and b - a > end - start for a, b, _ in found)


def _held(tag: str, known: Known) -> set[str]:
    """이름표에 낱말 단위로 든 상호의 거래처. 겹치면 긴 상호 — 긴 것이 붙여 쓴 꼴이면 없다."""
    names = _store_names(known)
    found = list(speakers.occurrences(tag, names))
    return {
        code
        for start, end, key in found
        if not (start and tag[start - 1].isalnum()) and not tag[end : end + 1].isalnum()
        if not _within((start, end), found)
        for code in names[key]
    }


def _tagged(case: Mapping[str, Any], rows: Sequence[str], known: Known) -> dict[str, Any]:
    """보낸 사람·말한 사람 인용이 상호가 든 이름표의 일부면 이름표 전체로 넓힌 건.

    AI 가 「푸른마트 박사장」을 「박사장」으로만 낼 수 있다. 본문과 섞지 않게, 줄 머리의 괄호로
    앞뒤 끝이 갈리고 안에 글자·숫자·띄어쓰기만 있는 이름표만 넓힌다."""

    def wide(data: object) -> object:
        if not (quote := _quote(data, rows)):
            return data
        row = rows[quote.line - 1]
        start = row.find(quote.quote)
        brackets = [i for i, c in enumerate(row) if unicodedata.mirrored(c)]
        left = max((i for i in brackets if i < start), default=None)
        right = min((i for i in brackets if i >= start + len(quote.quote)), default=None)
        if left is None or right is None or any(c.isalnum() for c in row[:left]):
            return data
        tag = row[left + 1 : right]
        if not all(c.isalnum() or c.isspace() for c in tag) or not _held(tag, known):
            return data
        return {"line": quote.line, "quote": tag.strip()}

    return {
        **case,
        "sender": wide(case.get("sender")),
        "speakers": [wide(x) for x in case.get("speakers") or []],
    }


def _cut_short(quote: _Quote, rows: Sequence[str], known: Known) -> bool:
    """인용이 그 줄의 더 긴 상호에서 잘라낸 말인가(「푸른마트 2호점장」의 「푸른마트」)."""
    found = list(speakers.occurrences(rows[quote.line - 1], _store_names(known)))
    spans = quote.spans(rows)
    return bool(spans) and all(_within(span, found) for span in spans)


def _called(word: str, known: Known, *, tag: bool = False) -> set[str]:
    """그 말이 가리키는 거래처: 이름·담당자 이름, 단어지도. `tag` 는 말한 사람의 이름표다 —
    「푸른마트 박사장」처럼 상호가 든 이름은 그 거래처다. 글 속의 말은 잘라 맞추지 않는다."""
    said = _names(word)
    codes = {
        c.code
        for c in known.customers
        if said & {key_of(c.name), key_of(c.name.split("(")[0]), key_of(c.contact)}
    }
    if not codes and tag:
        codes = _held(word, known)
    found = known.customer_words.get(key_of(word))
    if found:
        master = {c.code for c in known.customers}
        codes |= {h.code for h in found.common if h.code in master}
    return codes


def _phone(value: str) -> str:
    return "".join(c for c in value if c.isdigit())


def _directory(known: Known) -> tuple[dict[str, set[str]], dict[str, set[str]], list[str]]:
    """(거래처를 부르는 말 → 거래처, 전화번호 → 거래처, 품목 이름) — 말은 모두 `key_of`."""
    names: dict[str, set[str]] = {}
    phones: dict[str, set[str]] = {}
    for c in known.customers:
        for word in (c.name, c.name.split("(")[0], c.contact):
            if len(key := key_of(word)) > 1:
                names.setdefault(key, set()).add(c.code)
        if len(number := _phone(c.phone)) >= speakers.PHONE_DIGITS:
            phones.setdefault(number, set()).add(c.code)
    master = {c.code for c in known.customers}
    for key, code in known.nicknames:
        if len(key) > 1 and code in master:
            names.setdefault(key, set()).add(code)
    return names, phones, [key for p in known.products if (key := key_of(p.name))]


def _mixed(
    rows: Sequence[str],
    span: tuple[int, int],
    case: Mapping[str, Any],
    items: Mapping[str, Any] | None,
    known: Known,
) -> set[str] | None:
    """건 하나에 말한 사람이나 거래처가 둘 이상인가(`speakers.mixed`)."""
    evidence = _evidence(rows, span, case, items, known)
    marks = speakers.turns(rows, span, evidence)
    lines = list((items if items is not None else case).get("lines") or [])

    def changed(earlier: str, later: str) -> bool:
        return _changed(rows, span, lines, marks, earlier, later)

    return speakers.mixed(
        rows, span, evidence, lambda word: _called(word, known, tag=True), changed
    )


def _changed(
    rows: Sequence[str],
    span: tuple[int, int],
    lines: Sequence[Mapping[str, Any]],
    marks: Sequence[speakers.At],
    earlier: str,
    later: str,
) -> bool:
    """뒷사람의 품목 줄이 모두 앞사람이 시킨 같은 품목의 수량을 고친 것인가."""

    def who(quote: _Quote | None) -> str | None:
        return speakers.speaker_at(marks, quote.line) if quote else None

    goods = [_quote(row.get("said"), rows, span) for row in lines]
    cited = {q.line for q in goods if q}
    theirs = []
    for row, said in zip(lines, goods, strict=True):
        qty = _quote(row.get("qty"), rows, span)
        if later not in (who(said), who(qty)):
            continue
        before = _quote(row.get("before_qty"), rows, span)
        theirs.append(
            who(qty) == later
            and said is not None
            and (
                earlier in (who(said), who(before))
                or any(
                    n not in cited
                    and speakers.speaker_at(marks, n) == earlier
                    and any(_Quote(n, said.quote).spans(rows))
                    for n in range(span[0], span[1] + 1)
                )
            )
        )
    return bool(theirs) and all(theirs)


def _evidence(
    rows: Sequence[str],
    span: tuple[int, int],
    case: Mapping[str, Any],
    items: Mapping[str, Any] | None,
    known: Known,
) -> speakers.Evidence:
    """말한 사람을 가리는 근거."""
    names, phones, goods_names = _directory(known)
    case = _tagged(case, rows, known)

    def cited(data: object, within: tuple[int, int] | None = span) -> speakers.At | None:
        quote = _quote(data, rows, within)
        return (quote.line, quote.quote) if quote else None

    def cites(found: Sequence[object]) -> list[speakers.At]:
        return [at for data in found if (at := cited(data))]

    answer = items if items is not None else case
    lines = answer.get("lines")
    goods = None
    if lines is not None:
        goods = cites([row.get("said") for row in lines])
    party = case.get("party") or {}
    return speakers.Evidence(
        names,
        phones,
        goods_names,
        cites([party.get("address"), *(case.get("notes") or []), *(case.get("handoffs") or [])]),
        cited(case.get("sender"), None),
        cited(case.get("customer")),
        cites(case.get("speakers") or []),
        goods,
    )


def named_stores(text: str, case: Mapping[str, Any], known: Known) -> set[str]:
    """말한 사람이 여럿인 건에서 글에 밝혀진 거래처들."""
    rows = lines_of(text)
    return _mixed(rows, span_of(case, rows), case, None, known) or set()


def customer_of(
    text: str,
    case: Mapping[str, Any],
    known: Known,
    received: Received,
    items: Mapping[str, Any] | None = None,
) -> tuple[CustomerPick, str]:
    """(거래처, 표시). 품목 읽기 앞에서 그 거래처의 맥락을 고를 때도 쓴다."""
    rows = lines_of(text)
    span = span_of(case, rows)
    mixed = _mixed(rows, span, case, items, known)
    if "customer" in known.skip:
        return CustomerPick(None, reason="" if mixed is None else MANY_SPEAKERS), ""
    said = _quote(case.get("customer"), rows, span)
    party = case.get("party") or {}
    name = _quote(party.get("name"), rows, span)
    phone = _quote(party.get("phone"), rows, span)
    quoted = [q for q in (said, name) if q]
    words = [q.quote for q in quoted]
    tagged = _tagged(case, rows, known)
    tags = [
        _quote(x, rows)
        for found in (case, tagged)
        for x in (found.get("sender"), *(found.get("speakers") or []))
    ]
    named = {key_of(q.quote) for q in tags if q}
    signals = [
        set()
        if _cut_short(q, rows, known)
        else _called(q.quote, known, tag=key_of(q.quote) in named)
        for q in quoted
    ]
    if phone and (number := _phone(phone.quote)):
        signals.append({c.code for c in known.customers if _phone(c.phone) == number})
    # 거래처를 가리키는 말을 읽어 왔는데 원문에서 못 찾았으면 보낸 사람·이력으로 채우지 않는다
    claims = (case.get("customer"), party.get("name"), party.get("phone"))
    lost = not words and not phone and any(_half_backed(x) or _cites(x) for x in claims)
    if not words and not phone and not lost:
        sender = _quote(tagged["sender"], rows)
        if header := sender.quote if sender else received.sender:
            signals.append(_called(header, known, tag=True))
    signals = [s for s in signals if s]
    master = [c.code for c in known.customers]
    history = [c for c in dict.fromkeys(known.sender_codes) if c in master]
    guess = (case.get("customer") or {}).get("code")
    guessed = [guess] if guess in master else []

    def ask(pool: Collection[str], why: str) -> tuple[CustomerPick, str]:
        options = list(dict.fromkeys([*(c for c in master if c in pool), *guessed]))
        return CustomerPick(None, options, why), ""

    if mixed is not None:
        return ask(mixed.union(*signals), MANY_SPEAKERS)
    if signals:
        common = set.intersection(*signals)
        pool = common or set.union(*signals)
        if len(pool) == 1:
            return CustomerPick(pool.pop()), ""
        why = "같은 이름의 거래처가 여럿" if common else "이름·전화가 서로 다른 거래처를 가리킴"
        return ask(pool, why)
    if words or phone:
        return ask(history, "글에 적힌 거래처가 목록에 없음")
    if len(history) == 1 and not lost:
        return CustomerPick(history[0]), MARK_SENDER
    return ask(
        history, "거래처 근거를 원문에서 찾지 못함" if lost else "거래처를 알 수 있는 말이 없음"
    )


# ── 품목 ─────────────────────────────────────────────────────────────────────────────────


@dataclass
class _Pick:
    code: str | None = None
    mark: str = ""
    options: list[str] = field(default_factory=list)
    reason: str = ""
    sources: list[Source] = field(default_factory=list)
    literal: bool = False  # 적힌 말이 거래처의 말·품목 이름 그대로이고 겨룰 것이 없다


def _past_mark(day: str) -> str:
    return f"{MARK_PAST} {_md(day)}".strip()


def _md(ymd: str) -> str:
    try:
        day = date.fromisoformat(ymd[:10])
    except ValueError:
        return ymd
    return f"{day.month}/{day.day}"


def _pick(said: str, spec: str, row: Mapping[str, Any], known: Known) -> _Pick:
    """명세 「품목을 정하는 차례」. 채우거나(표시와 함께), 보기를 담아 묻는다."""
    products = {p.code: p for p in known.products}
    bought = {b.code: b for b in known.context.bought if b.code in products}
    ai = [c for c in dict.fromkeys([row.get("code"), *(row.get("matches") or [])]) if c in products]
    hits = known.words.get(key_of(said))
    own: Sequence[Hit] = hits.own if hits else ()
    common: Sequence[Hit] = hits.common if hits else ()
    others = [c for c in (hits.others if hits else ()) if c in products]
    names = [p.code for p in known.products if key_of(p.name) == key_of(said)]
    plausible_bought = [c for c in bought if c in ai and amounts.spec_fits(spec, products[c].spec)]

    def ask(codes: Sequence[str], reason: str) -> _Pick:
        return _Pick(options=list(dict.fromkeys([*codes, *others])), reason=reason)

    def past(code: str) -> _Pick:
        b = bought[code]
        return _Pick(code, _past_mark(b.last), sources=[Source(past=b.row)])

    def rivals(code: str, pool: Collection[str]) -> list[str]:
        """더 걸리는 것: 본 목록의 이름이 같고 규격만 다른 것, `find` 가 같은 말로 찾는 것.
        다른 거래처가 다른 품목으로 쓰는 말은 본 목록 밖이어도 말만으로는 못 정한다."""
        name = key_of(products[code].name)
        same = [c for c in products if key_of(products[c].name) == name and c in pool]
        return [
            c
            for c in dict.fromkeys([*same, *others])
            if c != code and amounts.spec_fits(spec, products[c].spec)
        ]

    # 1. 그 거래처 층 → 기준 자료의 이름 → 전체 층. 처음 맞은 값.
    layers: tuple[tuple[str, Sequence[str], Sequence[Hit]], ...] = (
        ("own", [h.code for h in own], own),
        ("name", names, ()),
        ("common", [h.code for h in common], common),
    )
    for layer, found, rows in layers:
        codes = [c for c in dict.fromkeys(found) if c in products]
        if not codes:
            continue
        fit = [c for c in codes if amounts.spec_fits(spec, products[c].spec)]
        if not fit:
            return ask([*codes, *ai], "적힌 규격이 품목의 규격과 다름")
        if len(fit) > 1:
            narrowed = [c for c in bought if c in fit]
            if len(narrowed) == 1:
                return past(narrowed[0])
            return ask(narrowed or fit, "같은 말의 품목이 여럿")
        code = fit[0]
        hit = next((h for h in rows if h.code == code), None)
        source = [Source(word=hit.id)] if hit else []
        if layer == "common" and hit and hit.source == "ai":
            if plausible_bought and code not in plausible_bought:
                return ask([code, *plausible_bought], "AI가 이은 말이 지난 주문과 다름")
            return _Pick(code, MARK_AI, sources=source)
        usual = hit and ({*names, *plausible_bought} - {code})
        name = key_of(products[code].name)
        literal = (
            layer != "common"
            and not {*others, *(h.code for h in common)} - {code}
            and sum(key_of(p.name) == name for p in known.products) == 1
        )
        return _Pick(code, MARK_USUAL if usual else "", sources=source, literal=literal)

    # 2. 지난 주문
    if len(plausible_bought) > 1:
        return ask(plausible_bought, "지난 주문에 맞는 품목이 여럿")
    if plausible_bought:
        code = plausible_bought[0]
        if more := rivals(code, bought):
            return ask([code, *more], "비슷한 품목이 더 있음")
        return past(code)

    # 3. 후보
    fit = [c for c in ai if c in known.shown and amounts.spec_fits(spec, products[c].spec)]
    if len(fit) == 1:
        code = fit[0]
        if known.cut:
            return ask([code], "후보를 다 보지 못함")
        if more := rivals(code, known.shown):
            return ask([code, *more], "비슷한 품목이 더 있음")
        return _Pick(code, MARK_AI)

    # 4. 묻는다
    if fit:
        return ask(fit, "맞는 품목이 여럿")
    if ai:
        return ask(ai, "적힌 규격이 품목의 규격과 다름" if spec else "맞는 품목을 정하지 못함")
    return ask([], "맞는 품목이 없음")


# ── 품목 줄 ──────────────────────────────────────────────────────────────────────────────


def _question(name: str, data: object, text: str, reply: str, options: Sequence[str]) -> Question:
    """AI 가 낸 문구·문안이 있으면 그것, 없으면 기본. 보기는 코드가 정한 것이다."""
    said = data if isinstance(data, Mapping) else {}
    return Question(
        name,
        str(said.get("text") or "").strip()[:200] or text,
        list(options),
        str(said.get("reply") or "").strip()[:200] or reply,
    )


def _overlaps(rows: Sequence[str], a: _Quote, b: _Quote) -> bool:
    if a.line != b.line:
        return False
    return any(s < e2 and s2 < e for s, e in a.spans(rows) for s2, e2 in b.spans(rows))


type _Taken = dict[tuple[int, int], Line]


def _take(rows: Sequence[str], quote: _Quote, taken: _Taken, line: Line) -> Line | None:
    """그 인용의 빈 자리를 잡는다. 남은 자리가 없으면 먼저 잡은 품목 줄을 돌려준다."""
    other = None
    for start, end in quote.spans(rows):
        cells = [(quote.line, i) for i in range(start, end)]
        owner = next((taken[c] for c in cells if c in taken), None)
        if owner is None:
            taken.update(dict.fromkeys(cells, line))
            return None
        other = other or owner
    return other


def _value(data: object) -> Number | None:
    value = data.get("value", data.get("qty")) if isinstance(data, Mapping) else None
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return amounts.number(value) if 0 < value < QTY_LIMIT else None


def _said_number(
    data: object, rows: Sequence[str], span: tuple[int, int], units: Collection[str]
) -> tuple[Number | None, _Quote | None, str, str]:
    """(수, 인용, 수 뒤의 말, 못 믿는 까닭). 인용에 적힌 하나뿐인 수와 같아야 믿는다."""
    quote = _quote(data, rows, span)
    value = _value(data)
    if quote is None or value is None:
        return None, quote, "", "수량 근거를 원문에서 찾지 못함"
    numbers = amounts.numbers_in(quote.quote, units)
    if len(numbers) > 1:
        return None, quote, "", "수가 둘 이상"
    if not numbers or numbers[0][0] != value or not quote.whole_number(rows):
        return None, quote, "", "원문의 수와 다름"
    return value, quote, numbers[0][1], ""


def same_place(rows: Sequence[str], a: Source, b: Source) -> bool:
    """두 인용이 원문에서 겹치는가."""
    if not all(0 < s.line <= len(rows) and s.quote for s in (a, b)):
        return False
    return _overlaps(rows, _Quote(a.line, a.quote), _Quote(b.line, b.quote))


def _past_qtys(code: str | None, known: Known) -> list[str]:
    found = [
        f"{line.qty}{line.unit}"
        for order in known.context.recent
        for line in order.lines
        if line.code == code and line.qty
    ]
    usual = [f"{b.qty}{b.unit}" for b in known.context.bought if b.code == code and b.qty]
    return list(dict.fromkeys(found or usual))


def _item_line(
    row: Mapping[str, Any],
    rows: Sequence[str],
    span: tuple[int, int],
    known: Known,
    kind: str,
    said_taken: _Taken,
    qty_taken: _Taken,
) -> Line:
    said = _quote(row.get("said"), rows, span)
    line = Line()
    products = {p.code: p for p in known.products}
    if said:
        line.raw = line.item = said.quote
        line.line_text = rows[said.line - 1].strip()
        line.evidence["code"] = [said.source()]
    else:
        raw = row.get("said")
        line.raw = line.item = str(raw.get("quote") or "") if isinstance(raw, Mapping) else ""
    spec = _quote(row.get("spec"), rows, span)
    line.spec = spec.quote if spec else ""
    if spec:
        line.evidence["spec"] = [spec.source()]

    pick = _Pick(reason="품목의 근거를 원문에서 찾지 못함")
    if "item" in known.skip:
        pick = _Pick()
    elif said:
        pick = _pick(said.quote, line.spec, row, known)
        if pick.code and not said.starts_word(rows):
            pick = _Pick(options=[pick.code], reason="품목 말이 낱말의 일부")
        if pick.code and _half_backed(row.get("spec")):
            pick = _Pick(options=[pick.code], reason="규격의 근거를 원문에서 찾지 못함")
        if first := _take(rows, said, said_taken, line):  # 두 줄 다 묻는다
            _unpick(first, "같은 말이 두 줄이 됨")
            pick = _Pick(options=first.item_cands, reason="같은 말이 두 줄이 됨")
    line.code, line.item_cands = pick.code, pick.options
    if pick.code:
        line.price = products[pick.code].price
        line.evidence.setdefault("code", []).extend(pick.sources)
    if pick.mark:
        line.marks["code"] = pick.mark
    if pick.reason:
        line.item_reason = pick.reason
        line.questions.append(_item_question(row.get("question"), pick.options))

    basis = {"word": {w.id for w in known.context.words}, "past": _past_rows(known)}
    for name, there in basis.items():
        # AI 가 없는 줄을 근거로 댔다. 글의 말만으로 정해지는 품목이면 그 근거만 버린다
        if (cited := row.get(name)) and cited not in there and pick.code and not pick.literal:
            _unpick(line, "지난 주문·단어지도에 없는 근거")
            break
        if cited in there:
            ref = Source(word=str(cited)) if name == "word" else Source(past=str(cited))
            line.evidence.setdefault("code", []).append(ref)

    _quantity(line, row, rows, span, known, kind, said, spec, qty_taken)
    return line


def _item_question(data: object, options: Sequence[str]) -> Question:
    return _question("code", data, "어느 품목인가요?", "어느 것 말씀이세요?", options)


def _unpick(line: Line, reason: str) -> None:
    """채운 품목을 되돌려 묻는다."""
    if line.code is None:
        return
    line.item_cands = [line.code]
    line.code, line.price, line.item_reason = None, None, reason
    line.marks.pop("code", None)
    line.questions.insert(0, _item_question(None, line.item_cands))


def _past_rows(known: Known) -> set[str]:
    return {b.row for b in known.context.bought} | {
        x.row for order in known.context.recent for x in order.lines
    }


def _quantity(
    line: Line,
    row: Mapping[str, Any],
    rows: Sequence[str],
    span: tuple[int, int],
    known: Known,
    kind: str,
    said: _Quote | None,
    spec: _Quote | None,
    qty_taken: _Taken,
) -> None:
    """수량·단위·곳별 수량."""
    p = next((x for x in known.products if x.code == line.code), None)
    unit_data = row.get("unit")
    unit_quote = _quote(unit_data, rows, span)
    unit_said = str(unit_data.get("value") or "").strip() if isinstance(unit_data, Mapping) else ""
    bad_unit = bool(unit_said) and (unit_quote is None or unit_said not in unit_quote.quote)
    if unit_quote and not bad_unit:
        line.evidence["unit"] = [unit_quote.source()]
    line.unit_raw = unit_said or None
    units = {unit_said, *(u for x in known.products for u in (x.unit, x.pack_piece))}
    before = _said_number(row.get("before_qty"), rows, span, units)
    if before[1]:
        line.evidence["before_qty"] = [before[1].source()]
    if before[0] is not None:
        line.from_qty = str(before[0])
    as_before = _quote(row.get("as_before"), rows, span)
    if as_before:
        line.evidence["as_before"] = [as_before.source()]
    if "qty" in known.skip:
        return

    def ask(reason: str, options: Sequence[str] = ()) -> None:
        line.qty = None
        line.qty_reason = reason
        line.marks.pop("qty", None)
        if not any(q.name == "qty" for q in line.questions):
            line.questions.append(
                _question(
                    "qty",
                    row.get("qty_question"),
                    "수량이 몇인가요?",
                    "몇 개 필요하세요?",
                    options,
                )
            )

    raw = row.get("places")
    places: Mapping[str, Any] = raw if isinstance(raw, Mapping) else {}
    place_rows = [x for x in places.get("rows") or [] if isinstance(x, Mapping)]
    each = bool(places.get("each"))
    place_tails: list[tuple[Number, str]] = []
    for x in place_rows:
        number, quote, after, _ = _said_number(x, rows, span, units)
        if number is not None:
            place_tails.append((number, after))
        line.place_qtys.append(Place(str(x.get("place") or "")[:100], number))
        if quote:
            line.evidence.setdefault("places", []).append(quote.source())

    data = row.get("qty")
    stated = _value(data) is not None or _quote(data, rows, span) is not None
    value, quote, tail, why = (
        _said_number(data, rows, span, units) if stated else (None, None, "", "")
    )
    if quote:
        line.evidence["qty"] = [quote.source()]
    line.qty_raw = value

    if as_before and not stated:
        ask("지난번처럼", _past_qtys(line.code, known))
        return
    if not stated and place_rows and not each:
        per_place = [x.qty for x in line.place_qtys]
        if None in per_place:
            ask("곳별 수량을 원문에서 확인하지 못함")
            return
        value = amounts.number(sum(x for x in per_place if x is not None))
    elif not stated:
        if kind in ("order", "change"):
            ask("수량이 적혀 있지 않음")
        return
    elif why:
        ask(why)
        return
    assert value is not None

    if quote:
        if any(q and _overlaps(rows, quote, q) for q in (said, spec)):
            ask("수량이 품목 말·규격과 겹침")
            return
        if other := _take(rows, quote, qty_taken, line):
            other.qty, other.qty_reason = None, "한 수량이 두 줄에 쓰임"
            if not any(q.name == "qty" for q in other.questions):
                other.questions.append(Question("qty", "수량이 몇인가요?", [], "몇 개 필요하세요?"))
            ask("한 수량이 두 줄에 쓰임")
            return

    written = [(value, tail), *place_tails]  # (수, 바로 뒤의 말)
    if p and any(
        (number, amounts.measure_name(amounts.plain(said_unit))) in amounts.measures(p.spec)
        for number, after in written
        if (said_unit := unit_said or after)
    ):
        ask("수량인지 규격인지 모름")
        return

    if place_rows:
        per_place = [x.qty for x in line.place_qtys]
        if each:
            if len(place_rows) < 2 or any(_unbacked(x) for x in place_rows):
                ask("곳마다의 곳을 알 수 없음")
                return
            line.conversion = f"곳마다 {value} × {len(place_rows)}곳"
            value = amounts.number(value * len(place_rows))
        elif stated and (
            None in per_place or amounts.number(sum(x for x in per_place if x is not None)) != value
        ):
            ask("곳별 합이 수량과 다름")
            return

    if not unit_said:  # 단위를 안 준 답: 수 뒤에 모르는 말이 남았으면 그것이 적힌 단위다
        unit_said = next((a for _, a in written if a and not _unit_after(a, units)), "")
        line.unit_raw = unit_said or None

    if bad_unit:
        ask("단위 근거를 원문에서 찾지 못함")
        return
    if p is None:  # 품목을 모르면 적힌 그대로. 단위가 품목에 달렸으면 정하지 않는다
        said_unit = unit_said or next((_unit_after(a, units) for _, a in written if a), "")
        open_unit = _open_unit(said_unit, line.item_cands, known)
        if open_unit == "unknown":
            ask(f"「{said_unit}」를 바꾸는 법을 모름 — 품목을 정해야 함")
        elif open_unit:
            line.qty, line.unit_flag = value, f"「{said_unit}」 단위를 확인"
            line.questions.append(Question("qty", line.unit_flag, [], "어느 단위로 필요하세요?"))
        else:
            line.qty, line.unit = value, unit_said or None
        return
    for _, after in written:
        found = _unit_after(after, units)
        if found and _same_unit(found) != _same_unit(unit_said or p.unit):
            line.unit_flag = f"적힌 단위 「{found}」를 확인"
            ask(line.unit_flag)
            return
    amount = _convert(value, unit_said, p, known)
    if amount.issue:  # 환산을 모르는 수를 남기면 단위만 골라 그 수로 확인된다
        line.unit, line.unit_flag = None, amount.issue
        line.questions.append(
            Question("qty", amount.issue, [], f"{p.unit}(으)로 몇 {p.unit} 필요하세요?")
        )
        ask(amount.issue)
        return
    line.qty, line.unit = amount.qty, amount.unit
    line.conversion = " · ".join(filter(None, [line.conversion, amount.conversion]))
    if not unit_said and not any(_unit_after(after, units) for _, after in written):
        line.unit_flag = f"단위 없음 — 단가표 단위({p.unit})로 채움"


# ── 배송일 ───────────────────────────────────────────────────────────────────────────────


def _day(
    data: object, quote: _Quote, rows: Sequence[str], base: date | None, *, moved: bool = False
) -> tuple[date | None, bool]:
    """(읽은 날, 적힌 그대로인가). 믿을 수 없으면 None.

    풀어 쓴 날은 센 기준 날(`from`)이 `base` 여야 한다. `moved`(머리줄의 받은 날이 접수한 날과
    다름)이면 기준을 밝히지 않은 답도 믿지 않는다."""
    value = data.get("value", data.get("date")) if isinstance(data, Mapping) else None
    try:
        day = date.fromisoformat(str(value))
    except ValueError:
        return None, False
    month, number = amounts.written_day(quote.quote)
    if not quote.whole_number(rows):
        return None, False
    if (month and month != day.month) or (number and number != day.day):
        return None, False
    if base and not base <= day <= base + timedelta(days=DATE_REACH):
        return None, False
    if base and number is None:
        since = data.get("from") if isinstance(data, Mapping) else None
        if (since != base.isoformat()) if since else moved:
            return None, False
    return day, number is not None


def _iso(value: str) -> date | None:
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _base_lost(draft: Draft, case: Mapping[str, Any]) -> bool:
    """머리줄의 받은 날을 적어 왔는데 받아들이지 않았다 — 풀어 쓴 날을 어느 날에서 셌는지
    믿지 못한다."""
    data = case.get("date")
    value = data.get("value", data.get("date")) if isinstance(data, Mapping) else None
    return value not in (None, "", draft.date)


def _masked(draft: Draft, rows: Sequence[str], known: Known) -> list[str]:
    """날짜 말을 찾을 줄. 대화 머리줄과 거래처·품목·주소로 쓰인 말 안의 글자는 비운다."""
    cells: set[tuple[int, int]] = set()

    def blank(line: int, start: int, end: int) -> None:
        cells.update((line, i) for i in range(start, end))

    header = ("date", "time", "sender", "customer", "party.name", "party.phone", "party.address")
    sources = [s for name in header for s in draft.evidence.get(name, [])]
    for line in draft.lines:  # 첫 근거가 적힌 말
        sources += [*line.evidence.get("code", [])[:1], *line.evidence.get("spec", [])]
    sources += draft.speakers
    for source in sources:
        if source.quote:
            for start, end in _Quote(source.line, source.quote).spans(rows):
                blank(source.line, start, end)
    names = [w for c in known.customers for w in (c.name, c.name.split("(")[0], c.contact)]
    names += [p.name for p in known.products]
    keys = {key for w in names if len(key := key_of(w)) > 1}
    keys |= {key for key, _ in known.nicknames if len(key) > 1}
    for number, text in enumerate(rows, 1):
        for start, end, _ in speakers.occurrences(text, keys):
            blank(number, start, end)
    for source in draft.evidence.get("date", []):
        for number, start, end in _headers(source, rows, _iso(draft.date)):
            blank(number, start, end)
    return [
        "".join(" " if (number, i) in cells else c for i, c in enumerate(text))
        for number, text in enumerate(rows, 1)
    ]


def _headers(
    date_quote: Source, rows: Sequence[str], received: date | None
) -> Iterator[tuple[int, int, int]]:
    """머리줄 날짜와 같은 꼴(숫자만 다름)이 같은 앞 기호 뒤에 적힌 자리 — AI 는 머리줄 하나만
    적어 온다. 바로 뒤에 붙은 그날의 요일까지."""
    runs = groupby(date_quote.quote, str.isdigit)
    shape = [None if digit else "".join(run) for digit, run in runs]
    if None not in shape:
        return
    pattern = "".join(r"\d+" if part is None else re.escape(part) for part in shape)
    lead = rows[date_quote.line - 1].partition(date_quote.quote)[0].rstrip()[-1:]
    if lead.isalnum():
        return
    for number, text in enumerate(rows, 1):
        for match in re.finditer(pattern, text):
            if text[: match.start()].rstrip()[-1:] != lead:
                continue
            end = match.end()
            month, day = amounts.written_day(match.group())
            if received and month and day:
                try:
                    weekday = amounts.WEEKDAYS[date(received.year, month, day).weekday()]
                except ValueError:
                    weekday = ""
                rest = text[end:].lstrip(" (")
                for word in (f"{weekday}요일", f"{weekday})"):
                    if weekday and rest.startswith(word):
                        end = len(text) - len(rest) + len(word)
                        break
            yield number, match.start(), end


def _clashes(
    rows: Sequence[str],
    masked: Sequence[str],
    numbers: Collection[int],
    day: date | None,
    base: date | None,
    known: Known,
    undone: Collection[tuple[int, int]] = frozenset(),
) -> list[str]:
    """그 줄들의 날짜 말 가운데 `day` 와 맞지 않는 것. `day` 가 None 이면 날짜 말 모두."""
    units = {u for p in known.products for u in (p.unit, p.pack_piece)}
    return [
        rows[number - 1][start:end].strip()
        for number in sorted(numbers)
        for start, end, agrees in amounts.day_words(masked[number - 1], day, base, units)
        if not (day and agrees) and not all((number, i) in undone for i in range(start, end))
    ]


def _delivery(
    draft: Draft,
    case: Mapping[str, Any],
    rows: Sequence[str],
    span: tuple[int, int],
    received: Received,
    known: Known,
    reasons: Sequence[object],
) -> None:
    base = _iso(draft.date)
    doubted = _base_lost(draft, case)
    found: dict[str, tuple[_Quote, bool]] = {}
    failed: list[_Quote] = []
    cited: set[int] = set()  # 받아들인 배송일 인용의 줄
    lost = False  # 배송일을 읽어 왔는데 근거를 원문에서 못 찾았다 — 기본값으로 덮지 않는다
    for data in case.get("delivery") or []:
        quote = _quote(data, rows, span)
        if quote is None:
            lost = lost or data.get("value", data.get("date")) not in (None, "")
            continue
        draft.evidence.setdefault("delivery", []).append(quote.source())
        day, literal = _day(data, quote, rows, base, moved=draft.date != received.date)
        if day is None or (doubted and not literal):
            failed.append(quote)
        else:
            found.setdefault(day.isoformat(), (quote, literal))
            cited.add(quote.line)
    said = [f"「{q.quote}」" for q in failed]
    masked = _masked(draft, rows, known)
    if not (failed or lost) and len(found) == 1:  # 같은 줄에 고른 날과 어긋나는 말이 있는가
        ((day_text, (quote, _)),) = found.items()
        undone = _covered(
            [
                q.source()
                for x in reasons
                if isinstance(x, Mapping) and x.get("why") in _DATE_UNDONE
                if (q := _quote(x, rows, span))
            ],
            rows,
        )
        day = date.fromisoformat(day_text)
        if other := _clashes(rows, masked, cited, day, base, known, undone):
            said = [f"「{w}」" for w in dict.fromkeys([quote.quote, *other])]
    elif not (failed or lost or found) and draft.kind == "order" and base:
        # 날짜 말이 있는데 배송일을 안 냈다 — 다음날로 채우지 않는다
        lines = range(span[0], span[1] + 1)
        words = _clashes(rows, masked, lines, None, base, known)
        said = [f"「{w}」" for w in dict.fromkeys(words)]
    if said or lost or len(found) > 1:
        draft.questions.append(
            Question("delivery", "배송일이 언제인가요?", sorted(found), "언제 받으시면 될까요?")
        )
        draft.date_flag = " · ".join(said) or ("배송일 근거를 원문에서 찾지 못함" if lost else "")
    elif found:
        ((day_text, (quote, literal)),) = found.items()
        draft.delivery_date = day_text
        if not literal:
            weekday = amounts.WEEKDAYS[date.fromisoformat(day_text).weekday()]
            draft.date_flag = f"「{quote.quote}」 → {_md(day_text)} {weekday}"
    elif draft.kind == "order" and base:
        draft.delivery_date = (base + timedelta(days=1)).isoformat()
        draft.date_flag = DATE_GUESSED


# ── 건 ───────────────────────────────────────────────────────────────────────────────────


def _header(draft: Draft, case: Mapping[str, Any], rows: Sequence[str], received: Received) -> None:
    """보낸 사람·받은 날·시각 — 대화의 머리줄, 없으면 접수한 것."""
    draft.speakers = [q.source() for x in case.get("speakers") or [] if (q := _quote(x, rows))]
    if sender := _quote(case.get("sender"), rows):
        draft.sender = sender.quote.strip()
        draft.evidence["sender"] = [sender.source()]
    if (quote := _quote(case.get("date"), rows)) and (
        day := _day(case.get("date"), quote, rows, None)[0]
    ):
        received_on = _iso(received.date)
        if not received_on or day <= received_on:
            draft.date = day.isoformat()
            draft.evidence["date"] = [quote.source()]
    if quote := _quote(case.get("time"), rows):
        value = str((case.get("time") or {}).get("value") or "")
        hour, _, minute = value.partition(":")
        if amounts.all_digits(hour, 2) and amounts.all_digits(minute, 2):
            draft.at = f"{draft.date} {value}"
        draft.evidence["time"] = [quote.source()]


def _extras(
    draft: Draft, case: Mapping[str, Any], rows: Sequence[str], span: tuple[int, int]
) -> None:
    party = case.get("party") or {}
    for name in ("name", "phone", "address"):
        if quote := _quote(party.get(name), rows, span):
            setattr(draft.party, name, quote.quote.strip())
            draft.evidence[f"party.{name}"] = [quote.source()]
    if (said := _quote(case.get("customer"), rows, span)) is not None:
        draft.evidence["customer"] = [said.source()]
    notes: list[str] = []
    for data in case.get("notes") or []:
        if not (quote := _quote(data, rows, span)):
            continue
        # 다른 날 배차표를 보는 사람이 읽도록 「내일」 뒤에 날을 붙인다. 대조는 배송일과 같다(#96)
        day, literal = _day(data, quote, rows, _iso(draft.date))
        if _base_lost(draft, case) and not literal:
            day = None
        written = all(amounts.written_day(quote.quote))
        notes.append(
            quote.quote.strip() + (f"({_md(day.isoformat())})" if day and not written else "")
        )
        draft.evidence.setdefault("note", []).append(quote.source())
    draft.note = " / ".join(notes)
    for name in ("more", "photo"):
        if quote := _quote(case.get(name), rows, span):
            setattr(draft, name, True)
            draft.evidence[name] = [quote.source()]
    for data in case.get("handoffs") or []:
        to, reason = str(data.get("to") or ""), str(data.get("reason") or "")[:200]
        if not to:
            continue
        draft.handoffs.append(Handoff(to, reason))
        if to == "상담":
            draft.consult = Consult(True, reason)
        if quote := _quote(data, rows, span):
            draft.evidence.setdefault("handoff", []).append(quote.source())


def _covered(sources: Sequence[Source], rows: Sequence[str]) -> set[tuple[int, int]]:
    """인용이 차지한 자리. 같은 인용이 여러 번이면 그만큼 차례로 덮는다."""
    taken: _Taken = {}
    for source in sources:
        if source.quote and 0 < source.line <= len(rows):
            _take(rows, _Quote(source.line, source.quote), taken, Line())
    return set(taken)


def _leftover(number: int, text: str, covered: set[tuple[int, int]]) -> Iterator[tuple[int, int]]:
    """그 줄에서 값의 인용을 뺀, 글자가 남은 조각(시작, 끝)."""
    start = 0
    for i in range(len(text) + 1):
        if i == len(text) or (number, i) in covered:
            if any(c.isalnum() for c in text[start:i]):
                yield start, i
            start = i + 1


def _sources(draft: Draft) -> list[Source]:
    """값이 된 인용. 규격·단위가 품목 말·수량의 인용 안에 있으면 따로 자리를 잡지 않는다.
    직원이 뺀 줄의 인용도 쓰인 것이다."""
    out = [s for found in draft.evidence.values() for s in found]
    out += draft.removed
    for line in draft.lines:
        outer = [*line.evidence.get("code", []), *line.evidence.get("qty", [])]
        for name, found in line.evidence.items():
            if name not in ("spec", "unit"):
                out += found
                continue
            out += [
                s for s in found if not any(o.line == s.line and s.quote in o.quote for o in outer)
            ]
    return out


def _unused(
    draft: Draft, rows: Sequence[str], span: tuple[int, int], reasons: Sequence[object]
) -> list[Unused]:
    covered = _covered(_sources(draft), rows)
    quoted: dict[str, list[Source]] = {}
    for data in reasons:
        if (quote := _quote(data, rows, span)) and isinstance(data, Mapping):
            quoted.setdefault(str(data.get("why") or ""), []).append(quote.source())
    why_cells = {why: _covered(found, rows) for why, found in quoted.items()}
    out = []
    for number in range(span[0], span[1] + 1):
        text = rows[number - 1]
        for start, end in _leftover(number, text, covered):
            cells = {(number, i) for i in range(start, end) if text[i].isalnum()}
            greeting = why_cells.get(GREETING, set())
            why = GREETING if cells <= greeting else ""
            if not why:
                others = (w for w, at in why_cells.items() if w != GREETING and cells & at)
                why = next(others, "")
            out.append(Unused(number, text[start:end].strip(" \t,.!?~·…-"), why))
    return out


def leftover(draft: Draft, rows: Sequence[str], reasons: Sequence[Unused]) -> list[Unused]:
    """줄을 합친 초안의 쓰이지 않은 원문. 까닭은 앞서 읽은 것에서 잇는다."""
    if not draft.span:
        return draft.unused
    quoted = [{"line": u.line, "quote": u.text, "why": u.why} for u in reasons if u.why]
    return _unused(draft, rows, (draft.span[0], draft.span[1]), quoted)


def loose_lines(text: str, drafts: Sequence[Draft]) -> list[Unused]:
    """어느 건에도 들지 않은 줄 — 묶음 위에 보인다."""
    rows = lines_of(text)
    inside = {n for d in drafts if d.span for n in range(d.span[0], d.span[1] + 1)}
    covered = _covered([s for d in drafts for s in _sources(d)], rows)
    return [
        Unused(number, line.strip())
        for number, line in enumerate(rows, 1)
        if number not in inside and any(_leftover(number, line, covered))
    ]


def missed_lines(text: str, drafts: Sequence[Draft], known: Known) -> list[Unused]:
    """어느 건에도 들지 않은 줄 가운데 빠진 건일 수 있는 것 — 나온 건의 것이 아닌 거래처의
    이름·전화나 보낸 사람 표시가 남았다."""
    rows = lines_of(text)
    loose = loose_lines(text, drafts)
    names, phones, goods = _directory(known)
    taken: set[str] = set()
    people: list[tuple[speakers.At, bool]] = []
    for d in drafts:
        if not d.span:
            continue
        aside = [  # 배송지·비고 속의 가게 이름은 나온 건의 거래처가 아니다
            (s.line, s.quote)
            for name in ("party.address", "note", "handoff")
            for s in d.evidence.get(name, [])
        ]
        here = speakers.Evidence(names, phones, goods, aside)
        taken = taken.union(*speakers.mentions(rows, (d.span[0], d.span[1]), here))
        taken |= {d.customer.code} if d.customer.code else set()
        people += [((s.line, s.quote), False) for s in d.evidence.get("sender", [])]
        people += [((s.line, s.quote), False) for s in d.speakers]
        people += [((s.line, s.quote), True) for s in d.evidence.get("customer", [])]

    def called(word: str) -> set[str]:
        said = _names(word)
        return _called(word, known) | {code for key, code in known.nicknames if key in said}

    found = speakers.strangers(
        rows,
        {u.line for u in loose},
        speakers.Evidence(names, phones, goods),
        taken,
        people,
        called,
    )
    return [u for u in loose if u.line in found]


def _said_again(
    line: Line, rows: Sequence[str], span: tuple[int, int], used: set[tuple[int, int]]
) -> bool:
    """이 줄의 값이 다 적힌 뒤에 같은 품목 말이 값이 되지 않고 다시 나온다 — 뒤의 말이 앞 말을
    뒤집었을 수 있다."""
    said = line.evidence["code"][0].quote  # 첫 근거는 적힌 말
    last = max(
        (s.line, rows[s.line - 1].rfind(s.quote) + len(s.quote))
        for found in line.evidence.values()
        for s in found
        if s.quote
    )
    for number in range(last[0], span[1] + 1):
        text = rows[number - 1]
        for start, end in _Quote(number, said).spans(rows):
            if (number, start) < last or (start and text[start - 1].isalpha()):
                continue
            if not any((number, i) in used for i in range(start, end)):
                return True
    return False


def _shown(number: Number, unit: str, p: Product | None, known: Known) -> str:
    """고를 수량 — 단가표 단위로 바꿀 수 있으면 바꾸고, 못 바꾸면 적힌 그대로."""
    amount = _convert(number, unit, p, known) if p else None
    if amount is None or amount.issue:
        return f"{number}{unit}"
    return f"{amount.qty}{amount.unit}"


def _values(line: Line) -> list[Source]:
    """수량의 근거."""
    return line.evidence.get("qty") or line.evidence.get("places") or []


def _attached(
    rows: Sequence[str], fix: _Quote, quotes: Sequence[Sequence[_Quote]], at: int
) -> bool:
    """고치는 말이 `at` 번째 품목의 것인가 — 그 품목·수량과 같은 줄이고 다른 품목보다 가깝다."""

    def gap(found: Sequence[_Quote]) -> int | None:
        return min(
            (
                max(s2 - e, s - e2, 0)
                for q in found
                if q.line == fix.line
                for s, e in fix.spans(rows)
                for s2, e2 in q.spans(rows)
            ),
            default=None,
        )

    near = gap(quotes[at])
    others = [g for i, found in enumerate(quotes) if i != at and (g := gap(found)) is not None]
    return near is not None and all(near <= g for g in others)


def _cited(data: object) -> Iterator[Mapping[str, Any]]:
    """AI 답의 모든 칸에 든 인용."""
    if isinstance(data, Mapping):
        if "quote" in data:
            yield data
        data = list(data.values())
    if isinstance(data, list):
        for value in data:
            yield from _cited(value)


def _earlier_qty(
    rows: Sequence[str],
    span: tuple[int, int],
    said: _Quote,
    mentioned: Collection[int],
    answer: object,
    others: Sequence[_Quote],
    goods: Collection[str],
    units: Collection[str],
    unit_said: str,
) -> tuple[Number, str] | None:
    """AI 가 `before_qty` 밖의 칸에 낸, 앞사람이 그 품목에 말한 수량 (수, 단위). 하나가 아니면 None.

    본문에서 수를 찾지 않는다 — 답의 인용만 본다. 그 품목 말 바로 뒤(사이에 다른 수·품목·쉼표가
    없는 자리)의 것만 그 품목의 수량이다. `others` 는 다른 품목 줄의 인용, `goods` 는 품목 말."""
    units = {*units, unit_said} - {""}
    own = key_of(said.quote)
    found: set[tuple[Number, str]] = set()
    for data in _cited(answer):
        quote = _quote(data, rows, span)
        if (
            quote is None
            or quote.line not in mentioned
            or not quote.whole_number(rows)
            or any(_overlaps(rows, quote, other) for other in others)
            or len(numbers := amounts.numbers_in(quote.quote, units)) != 1
        ):
            continue
        value, tail = numbers[0]
        row = rows[quote.line - 1]
        for _, start in _Quote(quote.line, said.quote).spans(rows):
            for _, end in quote.spans(rows):
                between = row[start:end]
                if (
                    end <= start
                    or "," in between
                    or [n for n, _ in amounts.numbers_in(between, units)] != [value]
                    or any(key not in own for _, _, key in speakers.occurrences(between, goods))
                ):
                    continue
                unit = _unit_after(tail, units) or _unit_after(row[end:].lstrip(), units)
                if unit or not unit_said:
                    found.add((value, unit))
    return found.pop() if len(found) == 1 else None


CHANGED_BY_OTHER = "가게를 밝히지 않은 다른 사람이 수량을 고침"
SAID_BY_TWO = "두 사람이 수량을 따로 말함"


def _other_people(
    draft: Draft,
    rows: Sequence[str],
    span: tuple[int, int],
    case: Mapping[str, Any],
    items: Mapping[str, Any] | None,
    known: Known,
    reasons: Sequence[Mapping[str, Any]],
) -> None:
    """한 품목의 수량을 두 사람이 말했으면 묻는다(#472).

    AI 가 낸 값의 인용이 놓인 줄을 누가 말했는지만 본다 — 본문에서 수량을 뽑지 않는다.
    마지막 수량을 말한 사람이 거래처를 밝히지 않았으면 묻는다. 밝혔으면 앞사람도 밝힌 사람이고
    고치는 말이 없을 때만 묻는다. 앞 수량을 모르면 고를 값 없이 앞사람의 줄을 보인다."""
    if (
        items is None
        or draft.kind not in ("order", "change")
        or "qty" in known.skip
        or draft.customer.reason == MANY_SPEAKERS
    ):
        return

    def called(word: str) -> set[str]:
        return _called(word, known, tag=True)

    e = _evidence(rows, span, case, items, known)
    marks = speakers.turns(rows, span, e)
    own = speakers.stores(rows, span, e, marks, called)
    ours = {draft.customer.code} if draft.customer.code else set(draft.customer.candidates)
    units = {u for p in known.products for u in (p.unit, p.pack_piece)}
    lines = list(zip(draft.lines, items.get("lines") or [], strict=True))
    goods = [_quote(row.get("said"), rows, span) for _, row in lines]
    cited = {q.line for q in goods if q}
    names = {key_of(p.name) for p in known.products} | set(known.words)
    names |= {key_of(q.quote) for q in goods if q}
    names.discard("")
    # 줄마다 품목과 수량의 인용 — 고치는 말이 어느 줄의 것인지 가른다
    values_of = [
        [_Quote(s.line, s.quote) for s in _values(line) if s.line and s.quote] for line, _ in lines
    ]
    mine = [[*([g] if g else []), *found] for g, found in zip(goods, values_of, strict=True)]
    before = [_quote(row.get("before_qty"), rows, span) for _, row in lines]
    taken = [q for found in mine for q in found] + [q for q in before if q]
    fixes = [
        q
        for x in reasons
        if x.get("why") in _DATE_UNDONE and (q := _quote(x, rows, span))
        if not any(_overlaps(rows, q, other) for other in taken)
    ]

    def told(who: str | None) -> bool:
        return who is not None and bool(own[who] & ours)

    def other(a: str | None, b: str | None) -> bool:
        if a is None or b is None:
            return False
        x, y = key_of(a), key_of(b)
        return x not in y and y not in x

    for at, ((line, row), said) in enumerate(zip(lines, goods, strict=True)):
        values = _values(line)
        final = line.qty_raw if line.qty_raw is not None else line.qty
        if not values or not said or final is None:
            continue
        who = speakers.speaker_at(marks, values[-1].line)
        first = speakers.speaker_at(marks, said.line)
        p = next((x for x in known.products if x.code == line.code), None)
        corrected = any(
            speakers.speaker_at(marks, c.line) == who and _attached(rows, c, mine, at)
            for c in fixes
        )

        unit = line.unit_raw or ""
        now = (
            f"{line.qty}{line.unit or ''}"
            if line.qty is not None
            else _shown(final, unit, p, known)
        )
        number, quote, tail, _ = _said_number(row.get("before_qty"), rows, span, units)
        was, earlier = "", None
        if number is not None and quote:
            earlier = speakers.speaker_at(marks, quote.line)
            was = _shown(number, _unit_after(tail, units) or unit, p, known)

        if was and was != now and other(earlier, who):
            if told(who) and (not told(earlier) or corrected):
                continue
            reason = SAID_BY_TWO if told(who) else CHANGED_BY_OTHER
            first = earlier
        else:
            # 앞 수량이 없으면 품목을 부른 사람과 수량을 말한 사람을 본다
            again = [
                n
                for n in range(span[0], span[1] + 1)
                if n not in cited and any(_Quote(n, said.quote).spans(rows))
            ]
            named = [first, *(speakers.speaker_at(marks, n) for n in again)]
            twice = [x for x in named if told(x) and other(x, who)]
            if told(who) and twice and not corrected:
                reason, first = SAID_BY_TWO, twice[0]
            elif not told(who) and other(first, who):
                reason = CHANGED_BY_OTHER
            else:
                continue
            mentioned = [
                n for n in sorted({said.line, *again}) if speakers.speaker_at(marks, n) == first
            ]
            others = [q for i, found in enumerate(mine) if i != at for q in found]
            others += [q for i, q in enumerate(before) if q and i != at]
            elsewhere = _earlier_qty(
                rows, span, said, mentioned, [case, items], others, names, units, unit
            )
            was = _shown(elsewhere[0], elsewhere[1] or unit, p, known) if elsewhere else ""
            if was == now:
                was = ""
        if was:
            text = f"{first} {was} → {who} {now}. 어느 수량인가요?"
            options = [was, now]
            reply = f"{was}, {now} 가운데 어느 수량인가요?"
        else:
            shown = " ".join(f"「{rows[n - 1].strip()}」" for n in mentioned)
            name = "" if first is None or first in shown else f"{first} "
            text = f"{name}{shown} → {who} {now}. 수량이 몇인가요?"
            options, reply = [], "몇 개 필요하세요?"
        # 어느 쪽 수인지 모른다 — 남기면 직원이 고른 수와 견줘 틀린 단위를 배운다
        line.qty_raw = None
        line.qty, line.qty_reason = None, reason
        line.marks.pop("qty", None)
        line.questions = [
            *(q for q in line.questions if q.name != "qty"),
            Question("qty", text, options, reply),
        ]


def check(
    text: str,
    case: Mapping[str, Any],
    items: Mapping[str, Any] | None,
    known: Known,
    received: Received,
) -> Draft:
    """건 읽기의 건 하나(`case`)와 그 건의 품목 답(`items`, 없으면 None)으로 초안을 낸다.

    `text` 는 읽기에 보낸 묶음의 원문 전체다. 한 번에 읽은 답은 `case` 를 `items` 로도 넘긴다.
    """
    rows = lines_of(text)
    span = span_of(case, rows)
    body = "\n".join(rows[span[0] - 1 : span[1]])
    kind: Kind = next((k for k in get_args(Kind) if k == case.get("kind")), "order")
    draft = Draft(
        original=body,
        text=body,
        sender=received.sender,
        at=received.at,
        date=received.date,
        kind=kind,
        span=list(span),
        source=received.source,
    )
    _header(draft, case, rows, received)
    draft.customer, mark = customer_of(text, case, known, received, items)
    if mark:
        draft.marks["customer"] = mark
    if not draft.customer.code and draft.kind != "other":
        draft.questions.append(
            Question(
                "customer", "어느 거래처인가요?", draft.customer.candidates, "어디신지 알려 주세요."
            )
        )
    _extras(draft, case, rows, span)
    answered = items if items is not None and draft.kind != "other" else {}
    said_taken: _Taken = {}
    qty_taken: _Taken = {}
    for row in answered.get("lines") or []:
        draft.lines.append(_item_line(row, rows, span, known, draft.kind, said_taken, qty_taken))
    reasons = [*(case.get("unused") or [])]
    if items is not None and items is not case:
        reasons += items.get("unused") or []
    _delivery(draft, case, rows, span, received, known, reasons)
    greetings = [q.source() for x in reasons if x.get("why") == GREETING if (q := _quote(x, rows))]
    used = _covered([*_sources(draft), *greetings], rows)
    for line in draft.lines:
        if draft.customer.reason == MANY_SPEAKERS:  # 누구의 품목인지 직원이 정한다
            _unpick(line, MANY_SPEAKERS)
        if line.code and _said_again(line, rows, span, used):
            _unpick(line, "뒤에서 같은 품목을 다시 말함")
    _other_people(draft, rows, span, case, items, known, reasons)
    draft.ref_past = any(line.evidence.get("as_before") for line in draft.lines)
    draft.mentioned_codes = list(dict.fromkeys(x.code for x in draft.lines if x.code))
    draft.mentioned_qtys = [str(x.qty) for x in draft.lines if x.qty is not None]
    draft.unused = _unused(draft, rows, span, reasons)
    return draft
