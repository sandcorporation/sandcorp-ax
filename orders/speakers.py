"""건 하나의 줄에 말한 사람이나 거래처가 둘 이상인가(#453). DB·AI 를 모르는 순수 함수.

AI 가 여러 사람의 주문을 한 건으로 낼 수 있어 답만 믿지 않는다. 글의 꼴을 아는 규칙은 없다 —
기준 자료의 이름·전화, AI 가 낸 인용이 놓인 자리, AI 가 낸 말한 사람만 본다.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from dataclasses import dataclass
from itertools import combinations, groupby

from orders.draft import key_of

PHONE_DIGITS = 7  # 이보다 짧은 번호는 글 속 다른 수와 겹친다

type At = tuple[int, str]  # (줄 번호, 글자)


@dataclass(frozen=True)
class Evidence:
    """말한 사람을 가리는 근거."""

    names: Mapping[str, Collection[str]]  # 거래처를 부르는 말(key_of) → 거래처
    phones: Mapping[str, Collection[str]]  # 전화번호(숫자만) → 거래처
    products: Collection[str]  # 품목 이름(key_of) — 그 안의 글자는 거래처 말이 아니다
    elsewhere: Sequence[At] = ()  # 배송지·비고 인용 — 거기 적힌 상호는 주문한 곳이 아니다
    sender: At | None = None  # 대화 머리줄의 보낸 사람
    customer: At | None = None  # 거래처를 부른 인용
    speakers: Sequence[At] = ()  # AI 가 낸 말한 사람
    goods: Sequence[At] | None = None  # 품목을 부른 말. 아직 모르면 None


def _digits(text: str) -> str:
    return "".join(c for c in text if c.isdigit())


def occurrences(text: str, keys: Collection[str]) -> Iterator[tuple[int, int, str]]:
    """`text` 에 적힌 말(띄어쓰기·대소문자 무시) — (시작, 끝, 말)."""
    flat = [(f, i) for i, c in enumerate(text) if not c.isspace() for f in c.casefold()]
    joined = "".join(f for f, _ in flat)
    for key in keys:
        at = joined.find(key)
        while at >= 0:
            yield flat[at][1], flat[at + len(key) - 1][1] + 1, key
            at = joined.find(key, at + 1)


def mentions(rows: Sequence[str], span: tuple[int, int], e: Evidence) -> list[set[str]]:
    """건의 줄에 적힌 거래처의 이름·전화마다 그것이 가리키는 거래처."""
    out: list[set[str]] = []
    for n in range(span[0], span[1] + 1):
        row = rows[n - 1]
        aside = [q for line, q in e.elsewhere if line == n]
        covered = [(at, at + len(q)) for q in aside if (at := row.find(q)) >= 0]
        names = [
            (start, end, key)
            for start, end, key in occurrences(row, e.names)
            if not (start and row[start - 1].isalpha())  # 「미래떡집」 안의 「떡집」이 아니다
        ]
        longer = [(s, t) for s, t, _ in [*names, *occurrences(row, e.products)]]
        out += [
            set(e.names[key])
            for start, end, key in names
            if not any(a <= start and end <= b for a, b in covered)
            and not any(a <= start and end <= b and b - a > end - start for a, b in longer)
        ]
        digits = _digits(row)
        out += [
            set(codes)
            for phone, codes in e.phones.items()
            if phone in digits and not any(phone in _digits(q) for q in aside)
        ]
    return out


def _folded(text: str) -> str:
    """이어진 숫자를 하나로 — 머리줄의 날짜·시각이 달라도 같은 자리다."""
    runs = groupby(unicodedata.normalize("NFKC", text), str.isdigit)
    return "".join("0" if digit else "".join(run) for digit, run in runs)


def _same_slot(
    rows: Sequence[str], span: tuple[int, int], anchor: At, *, bracketed: bool = False
) -> list[At]:
    """인용 `anchor` 와 같은 자리(같은 앞 글자, 같은 뒤 기호)에 다른 말이 적힌 줄.

    `bracketed` 는 괄호에 든 인용만 자리로 본다."""
    line, quote = anchor
    row = rows[line - 1]
    at = row.find(quote)
    if at < 0:
        return []
    head = _folded(row[:at])
    mark = _folded(row[at + len(quote) :].lstrip())[:1]
    if not mark or mark.isalnum():
        return []
    if (
        bracketed
        and not all(  # 짝이 있는 괄호 — 「[」「<」
            c and unicodedata.mirrored(c) for c in (head.rstrip()[-1:], mark)
        )
    ):
        return []
    out = []
    for n in range(span[0], span[1] + 1):
        text = _folded(rows[n - 1])
        if n == line or not text.startswith(head):
            continue
        word, found, _ = text[len(head) :].partition(mark)
        word = word.strip()
        if (
            found
            and any(c.isalpha() for c in word)
            and all(c.isalnum() or c.isspace() for c in word)
            and len(word.split()) <= len(quote.split()) + 1
        ):
            # 자리는 접은 글로 맞추되 이름은 적힌 숫자 그대로 — 「2호점」이 「0호점」이 되지 않게
            written = re.search(
                re.escape(word).replace("0", r"\d+"), unicodedata.normalize("NFKC", rows[n - 1])
            )
            out.append((n, written[0] if written else word))
    return out


def turns(rows: Sequence[str], span: tuple[int, int], e: Evidence) -> list[At]:
    """누가 말하기 시작한 자리 (줄 번호, 이름) — 줄 차례."""

    def thing(line: int, word: str) -> bool:  # 「쌀: 2포」 꼴의 쌀은 사람이 아니라 품목이다
        key = key_of(word)
        return key in e.products or any(
            n == line and (key in key_of(said) or key_of(said) in key) for n, said in e.goods or ()
        )

    marks = set(e.speakers)
    anchors = [(e.sender, False), (e.customer, True), *((at, False) for at in e.speakers)]
    for anchor, bracketed in anchors:
        if anchor is None:
            continue
        found = _same_slot(rows, span, anchor, bracketed=bracketed)
        if others := [at for at in found if not thing(*at)]:
            marks |= {anchor, *others}
    if e.sender:
        marks.add(e.sender)
    return sorted(marks)


def speaker_at(marks: Sequence[At], line: int) -> str | None:
    """그 줄을 말한 사람. 앞에 이름이 없으면 None."""
    return next((who for n, who in reversed(marks) if n <= line), None)


def stores(
    rows: Sequence[str],
    span: tuple[int, int],
    e: Evidence,
    marks: Sequence[At],
    called: Callable[[str], set[str]],
) -> dict[str, set[str]]:
    """말한 사람마다 밝힌 거래처 — 이름에 든 것과 자기 말에 적은 것."""
    out = {who: set(called(who)) for _, who in marks}
    for n in range(span[0], span[1] + 1):
        if (who := speaker_at(marks, n)) is not None:
            out[who] = out[who].union(*mentions(rows, (n, n), e))
    return out


def _speakers(
    marks: Sequence[At], span: tuple[int, int], e: Evidence, same: Callable[[str, str], bool]
) -> list[str]:
    """품목을 말한 사람들. 품목 줄을 아직 모르면 말한 사람 모두."""
    out = []
    for i, (line, who) in enumerate(marks):
        end = next((n - 1 for n, w in marks[i + 1 :] if not same(who, w)), span[1])
        if e.goods is None or any(line <= n <= end for n, _ in e.goods):
            out.append(who)
    return out


def _same(a: str, b: str, called: Callable[[str], set[str]]) -> bool:
    x, y = key_of(a), key_of(b)
    return x in y or y in x or bool(called(a) & called(b))


def strangers(
    rows: Sequence[str],
    numbers: Collection[int],
    e: Evidence,
    taken: Collection[str],
    people: Sequence[tuple[At, bool]],
    called: Callable[[str], set[str]],
) -> set[int]:
    """`numbers` 의 줄 가운데 이미 나온 건의 것이 아닌 거래처나 보낸 사람이 적힌 줄.

    `taken` 은 나온 건의 거래처, `people` 은 나온 건의 보낸 사람·말한 사람 인용과 그것을 괄호
    자리로만 볼지."""
    out = {
        n for n in numbers if any(codes.isdisjoint(taken) for codes in mentions(rows, (n, n), e))
    }
    for anchor, bracketed in people:
        for n, word in _same_slot(rows, (1, len(rows)), anchor, bracketed=bracketed):
            if (
                n in numbers
                and key_of(word) not in e.products
                and not called(word) & set(taken)
                and not any(_same(word, who, called) for (_, who), _ in people)
            ):
                out.add(n)
    return out


def mixed(
    rows: Sequence[str],
    span: tuple[int, int],
    e: Evidence,
    called: Callable[[str], set[str]],
    changed: Callable[[str, str], bool],
) -> set[str] | None:
    """말한 사람이나 거래처가 둘 이상이면 거론된 거래처(모르면 빈 집합), 하나면 None.

    `called` 는 그 말이 가리키는 거래처, `changed(앞사람, 뒷사람)` 은 뒷사람이 앞사람의
    수량만 고쳤는가다."""

    def same(a: str, b: str) -> bool:
        return _same(a, b, called)

    named = mentions(rows, span, e)
    marks = turns(rows, span, e)
    speakers = _speakers(marks, span, e, same)
    own = stores(rows, span, e, marks, called)
    two = any(a.isdisjoint(b) for a, b in combinations(named, 2))
    # 본문에서만 같은 거래처를 밝힌 사람은 앞사람의 수량을 고친 때만 그 거래처의 말이다(#472)
    people = list(dict.fromkeys(speakers))
    if not two and all(
        same(a, b) or (own[a] & own[b] and changed(a, b)) for a, b in combinations(people, 2)
    ):
        return None
    return set().union(*named, *(called(w) for w in speakers))
