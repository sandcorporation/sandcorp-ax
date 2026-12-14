"""대조가 인용을 글자로 확인하는 데 쓰는 것: 적힌 수(숫자·한글 수), 규격, 월·일. 순수 함수다."""

from __future__ import annotations

import unicodedata
from collections.abc import Collection, Iterator
from datetime import date, timedelta
from itertools import pairwise

from orders.draft import Number, key_of

# ── 수 ───────────────────────────────────────────────────────────────────────────────────

_NATIVE_TENS = {
    "열": 10, "스물": 20, "스무": 20, "서른": 30, "마흔": 40,
    "쉰": 50, "예순": 60, "일흔": 70, "여든": 80, "아흔": 90,
}  # fmt: skip
_NATIVE_ONES = {
    "하나": 1, "다섯": 5, "여섯": 6, "일곱": 7, "여덟": 8, "아홉": 9,
    "한": 1, "두": 2, "둘": 2, "세": 3, "셋": 3, "석": 3, "네": 4, "넷": 4, "넉": 4,
}  # fmt: skip
_SINO = {"일": 1, "이": 2, "삼": 3, "사": 4, "오": 5, "육": 6, "칠": 7, "팔": 8, "구": 9}
_SINO_SCALE = {"십": 10, "백": 100, "천": 1000, "만": 10000}
# 다른 말의 첫 글자로도 흔한 수 — 뒤에 단위가 있어야 수로 센다
_WEAK = frozenset({"한", "두", "세", "석", "네", "넉", "열", *_SINO, *_SINO_SCALE})
_HALF = "반"


def number(value: float) -> Number:
    return int(value) if float(value).is_integer() else round(value, 3)


def digits(text: str) -> Iterator[tuple[int, int, float]]:
    """(시작, 끝, 수). 자릿수 쉼표와 소수점, 뒤에 붙은 십·백·천·만까지."""
    i = 0
    while i < len(text):
        if text[i] not in "0123456789":
            i += 1
            continue
        start = i
        while i < len(text) and text[i] in "0123456789":
            i += 1
        whole = text[start:i]
        while text[i : i + 1] == "," and all_digits(text[i + 1 : i + 4], 3):
            whole += text[i + 1 : i + 4]
            i += 4
        if text[i : i + 1] == "." and all_digits(text[i + 1 : i + 2], 1):
            end = i + 1
            while end < len(text) and text[end] in "0123456789":
                end += 1
            whole += text[i:end]
            i = end
        value = float(whole)
        while i < len(text) and text[i] in _SINO_SCALE:
            value *= _SINO_SCALE[text[i]]
            i += 1
        yield start, i, value


def all_digits(text: str, size: int) -> bool:
    return len(text) == size and all(c in "0123456789" for c in text)


def _korean(token: str) -> tuple[list[tuple[str, float]], str]:
    """낱말 앞의 한글 수 [(읽은 말, 값)] 과 나머지."""
    found: list[tuple[str, float]] = []
    rest = token
    for tens, ten in _NATIVE_TENS.items():
        if rest.startswith(tens):
            rest = rest[len(tens) :]
            found.append((tens, ten))
            break
    while one := next((w for w in _NATIVE_ONES if rest.startswith(w)), ""):
        rest = rest[len(one) :]
        if found and found[-1][0] in _NATIVE_TENS:  # 「열두」
            word, value = found.pop()
            found.append((word + one, value + _NATIVE_ONES[one]))
        else:  # 「두세」는 수 둘
            found.append((one, _NATIVE_ONES[one]))
    if found:
        return found, rest
    total, digit, used = 0, 0, ""
    while rest and (rest[0] in _SINO or rest[0] in _SINO_SCALE):
        letter, rest = rest[0], rest[1:]
        used += letter
        if letter in _SINO:
            digit = _SINO[letter]
        else:
            total += (digit or 1) * _SINO_SCALE[letter]
            digit = 0
    return ([(used, total + digit)] if used else []), rest


def numbers_in(quote: str, units: Collection[str] = ()) -> list[tuple[Number, str]]:
    """인용에 적힌 수(숫자·한글 수)와 그 바로 뒤에 붙거나 이어지는 말."""
    text = unicodedata.normalize("NFKC", quote)
    known = tuple(u for u in units if u)
    found: list[tuple[Number, str]] = []
    pieces, done = [], 0
    for start, end, value in digits(text):
        found.append((number(value), word_of(text[end:].lstrip(" "))))
        attached = word_of(text[end:])
        if attached.endswith(_HALF):  # 「2포반」
            found.append((0.5, ""))
        pieces.append(text[done:start])
        done = end + len(attached)
    # 숫자와 거기 붙은 말은 한 낱말(0)로 남긴다 — 한글 수로 다시 세지 않는다
    plain = " 0 ".join([*pieces, text[done:]])
    words = "".join(c if c.isalnum() else " " for c in plain).split()
    for i, token in enumerate(words):
        if token == _HALF:
            found.append((0.5, ""))
            continue
        if token.endswith(_HALF) and token.startswith(known):
            found.append((0.5, ""))
        numbers, rest = _korean(token)
        after = rest or (words[i + 1] if i + 1 < len(words) else "")
        for word, value in numbers:
            alone = not rest and len(words) == 1
            if word in _WEAK and not alone and not (after and after.startswith(known)):
                continue
            found.append((number(value), after))
        if numbers and rest.endswith(_HALF):
            found.append((0.5, ""))
    return found


def word_of(text: str) -> str:
    end = 0
    while end < len(text) and text[end].isalpha():
        end += 1
    return text[:end]


def cuts_number(text: str, start: int, end: int) -> bool:
    """`text[start:end]` 가 수의 가운데를 자르는가 — 「15포」의 「5포」, 「스물다섯」의 「다섯」."""
    before, part, after = text[:start], text[start:end], text[end:]
    if part[:1].isdigit():
        return before[-1:].isdigit() or (before[-1:] in (".", ",") and before[-2:-1].isdigit())
    numeral = part.startswith((*_NATIVE_ONES, *_SINO, *_SINO_SCALE))
    if numeral and before.endswith((*_NATIVE_TENS, *_SINO_SCALE)):
        return True
    return part[-1:].isdigit() and (
        after[:1].isdigit() or (after[:1] in (".", ",") and after[1:2].isdigit())
    )


# ── 규격 ─────────────────────────────────────────────────────────────────────────────────

MEASURE_NAMES = {
    "키로": "kg",
    "킬로": "kg",
    "그램": "g",
    "리터": "l",
    "미리": "ml",
    "밀리": "ml",
    "cc": "ml",
}


def plain(text: str) -> str:
    return key_of(unicodedata.normalize("NFKC", text))


def measure_name(word: str) -> str:
    word = word.removesuffix("짜리").removesuffix("들이")
    return MEASURE_NAMES.get(word, word)


def measures(text: str) -> list[tuple[float, str]]:
    flat = plain(text)
    return [(value, measure_name(word_of(flat[end:]))) for _, end, value in digits(flat)]


def spec_fits(written: str, spec: str) -> bool:
    """적힌 규격이 품목의 규격과 어긋나지 않는가. 안 적었으면 맞는 것으로 본다."""
    said, has = plain(written), plain(spec)
    if not said or said == has:
        return True
    mine, theirs = measures(written), measures(spec)
    if mine:
        return all(any(n == m and (not u or u == v) for m, v in theirs) for n, u in mine)
    return said in has


# ── 날짜 ─────────────────────────────────────────────────────────────────────────────────


def written_day(quote: str) -> tuple[int | None, int | None]:
    """인용에 숫자로 적힌 (월, 일). 없으면 None."""
    text = unicodedata.normalize("NFKC", quote)
    runs = [(s, e, int(v)) for s, e, v in digits(text) if v.is_integer()]
    month = day = None
    for i, (_, end, value) in enumerate(runs):
        after = text[end:].lstrip(" ")
        if after.startswith("월"):
            month = value
            if i + 1 < len(runs) and not text[runs[i + 1][1] :].lstrip(" ").startswith("일"):
                day = runs[i + 1][2]
        elif after.startswith("일"):
            day = value
    if month is None and day is None:
        for start, end, written in digits(text):  # 「12/15」「12.15」「2026-12-15」
            if written != int(written) and text[start:end].count(".") == 1:
                left, right = text[start:end].split(".")
                month, day = int(left), int(right)
        for (_, e1, a), (s2, _, b) in pairwise(runs):
            if text[e1:s2].strip() in ("/", "-", "."):
                month, day = a, b
    return month, day


# ── 날짜 말 ──────────────────────────────────────────────────────────────────────────────
# 날을 가리키는 닫힌 달력 말이 어디 있고 고른 날과 맞는지만 본다. 묻게 할 때만 쓰고 여기서 날을
# 만들지 않는다. 문장의 꼴은 읽지 않는다.

WEEKDAYS = "월화수목금토일"
# 기준 날에서 세는 말: (말, 며칠 뒤, 낱말 첫머리에서만 — 「입금일」「우리 식당일」「보낼」이 아니다)
_FROM_BASE = (
    ("내일모레", 2, False),
    ("낼모레", 2, True),
    ("그글피", 4, False),
    ("오늘", 0, False),
    ("금일", 0, True),
    ("당일", 0, True),
    ("내일", 1, False),
    ("명일", 1, True),
    ("익일", 1, True),
    ("낼", 1, True),
    ("모레", 2, False),
    ("글피", 3, False),
)
_COUNTED_DAYS = {"이틀": 2, "사흘": 3, "나흘": 4, "일주일": 7}  # 「뒤」「후」가 붙어야 날이다
_LATER = ("뒤", "후")
_SPANS = ("주", "말", "달", "월")  # 이렇게 끝나는 말은 하루가 아니라 여러 날이다
# (말, 몇 주·달 뒤, 낱말 첫머리에서만)
_WEEKS = (("다다음", 2, False), ("다음", 1, False), ("이번", 0, False), ("담", 1, True))
# 「N일」 뒤에 붙으면 날이 아니다 — 「3일치」「2일분」「일회용」「일반」
_NOT_A_DAY = ("치", "분", "간", "회", "반", "째", "당", "용")
# 「12/15」 꼴 뒤에 오면 날이 아니다 — 「1/2 박스」「3-12번지」
_AFTER_NUMBER = ("개", "번", "호", "동", "cm", "mm", "m", *MEASURE_NAMES, *MEASURE_NAMES.values())


def day_words(
    text: str, day: date | None, base: date | None, units: Collection[str] = ()
) -> list[tuple[int, int, bool]]:
    """`text` 에서 날을 가리키는 말마다 (시작, 끝, `day` 와 맞는가). `base` 는 「내일」을 세는 날,
    `units` 는 수 뒤에 오면 날이 아니라 수량인 말.

    「다음 주」「12월」은 하루를 정하지 않는다 — 하루를 가리키는 말이 함께 없으면 맞지 않는다."""
    # 자리가 밀리지 않게 한 글자씩 편다
    flat = "".join(n if len(n := unicodedata.normalize("NFKC", c)) == 1 else c for c in text)
    found = [*_named_days(flat, day, base), *_numbered_days(flat, day, base, units)]
    spans = [flat[start:end].endswith(_SPANS) for start, end, _ in found]
    pointed = not all(spans)
    return sorted(
        (start, end, agrees and (pointed or not span))
        for (start, end, agrees), span in zip(found, spans, strict=True)
    )


def _starts_word(text: str, i: int) -> bool:
    return not (i and text[i - 1].isalpha())


def _after(day: date | None, base: date | None, days: int) -> bool:
    return day is not None and base is not None and day == base + timedelta(days=days)


def _named_days(text: str, day: date | None, base: date | None) -> Iterator[tuple[int, int, bool]]:
    """요일, 「내일」처럼 세는 말, 「다음 주」「담달」「주말」."""
    i = 0
    while i < len(text):
        end, agrees = _named_day(text, i, day, base)
        if end:
            yield i, end, agrees
        i = end or i + 1


def _named_day(text: str, i: int, day: date | None, base: date | None) -> tuple[int, bool]:
    """`i` 에서 시작하는 날짜 말의 (끝, 맞는가). 없으면 (0, False)."""
    head = text[i]
    if head in WEEKDAYS:
        for tail in ("요일", "욜"):
            if text.startswith(tail, i + 1):
                return i + 1 + len(tail), day is not None and day.weekday() == WEEKDAYS.index(head)
    if head == "(" and text[i + 2 : i + 3] == ")" and (inner := text[i + 1]) in WEEKDAYS:
        return i + 3, day is not None and day.weekday() == WEEKDAYS.index(inner)
    for word, ahead, first in _FROM_BASE:
        if not text.startswith(word, i) or (first and not _starts_word(text, i)):
            continue
        if word == "낼" and text.startswith("게", i + 1):  # 「낼게요」
            continue
        return i + len(word), _after(day, base, ahead)
    for word, ahead in _COUNTED_DAYS.items():
        if text.startswith(word, i):
            rest = text[i + len(word) :].lstrip(" ")
            if rest.startswith(_LATER):
                return len(text) - len(rest) + 1, _after(day, base, ahead)
    return _named_span(text, i, day, base)


def _named_span(text: str, i: int, day: date | None, base: date | None) -> tuple[int, bool]:
    """「다음 주」「이번 달」「주말」 — 그 주·달 안의 날이면 맞는다."""
    weekend = day is not None and day.weekday() >= 5
    for word, ahead, first in _WEEKS:
        if not text.startswith(word, i) or (first and not _starts_word(text, i)):
            continue
        at = i + len(word)
        if not first and text.startswith(" ", at):
            at += 1
        unit, tail = text[at : at + 1], text[at + 1 : at + 2]
        if unit == "주" and tail not in ("문", "소", "세"):  # 「이번 주문」「다음 주소」「주세요」
            weeks = (
                day is not None
                and base is not None
                and (day - timedelta(days=day.weekday())) - (base - timedelta(days=base.weekday()))
                == timedelta(weeks=ahead)
            )
            if tail == "말":
                return at + 2, weeks and weekend
            return at + 1, weeks
        if unit == "달" and tail != "라":  # 「다음 달라」
            months = (
                day is not None
                and base is not None
                and (day.year - base.year) * 12 + day.month - base.month == ahead
            )
            return at + 1, months
    if text.startswith("주말", i):
        return i + 2, weekend
    return 0, False


def _numbered_days(
    text: str, day: date | None, base: date | None, units: Collection[str]
) -> Iterator[tuple[int, int, bool]]:
    """숫자로 적힌 날: 「12월 18일」「18일」「12월」「12/18」「2026-12-18」「3일 뒤」."""
    counted = tuple(u for u in (*units, *_AFTER_NUMBER) if u)
    chains: list[list[tuple[int, int]]] = []  # 「/」「-」「.」로 이어진 숫자
    for start, end in _digit_runs(text):
        if chains:
            last = chains[-1]
            between = text[last[-1][1] : start]
            year = last[0][1] - last[0][0] == 4  # 「2026. 12. 18」
            if (between.strip() if year else between) in ("/", "-", "."):
                last.append((start, end))
                continue
        chains.append([(start, end)])
    month: tuple[int, int, int] | None = None  # 「N월」의 (시작, 끝, 달)
    for chain in chains:
        start, end = chain[0][0], chain[-1][1]
        values = [int(text[s:e]) for s, e in chain]
        opened, month = month, None
        if len(chain) > 1:
            year = chain[0][1] - chain[0][0] == 4
            if len(chain) != (3 if year else 2):  # 전화번호
                continue
            m, d = values[-2:]
            if not (1 <= m <= 12 and 1 <= d <= 31):
                continue
            rest = text[end:].lstrip(" ")
            sep = text[chain[0][1] : chain[1][0]]
            if not year and (
                rest.startswith(counted)
                or (sep == "." and rest[:1].isascii() and rest[:1].isalpha())
            ):
                continue
            agrees = day is not None and (day.month, day.day) == (m, d)
            yield start, end, agrees and (not year or (day is not None and day.year == values[0]))
            continue
        value = values[0]
        rest = text[end:].lstrip(" ")
        at = len(text) - len(rest)
        joined = opened and not text[opened[1] : start].strip() and not rest.startswith(counted)
        if opened and joined:  # 「12월 18」「12월 18일」
            stop = at + 1 if rest.startswith("일") else end
            yield opened[0], stop, day is not None and (day.month, day.day) == (opened[2], value)
            continue
        if opened:
            yield opened[0], opened[1], day is not None and day.month == opened[2]
        if rest.startswith("월") and 1 <= value <= 12:
            month = (start, at + 1, value)
        elif rest.startswith(("일", "주")):
            after = text[at + 1 :]
            later = after.lstrip(" ")
            if later.startswith(_LATER):  # 「3일 뒤」「2주 후」
                days = value * (7 if rest.startswith("주") else 1)
                stop = len(text) - len(later) + 1
                yield start, stop, days <= 366 and _after(day, base, days)
            elif (
                rest.startswith("일")
                and 1 <= value <= 31
                and not after.startswith(_NOT_A_DAY)
                and not later.startswith("동안")
            ):
                yield start, at + 1, day is not None and day.day == value
    if month:
        yield month[0], month[1], day is not None and day.month == month[2]


def _digit_runs(text: str) -> Iterator[tuple[int, int]]:
    i = 0
    while i < len(text):
        end = i
        while end < len(text) and text[end] in "0123456789":
            end += 1
        if end > i:
            yield i, end
        i = max(end, i + 1)
