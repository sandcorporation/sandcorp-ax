"""대조가 인용을 글자로 확인하는 데 쓰는 것: 적힌 수(숫자·한글 수), 규격, 월·일. 순수 함수다."""

from __future__ import annotations

import unicodedata
from collections.abc import Collection, Iterator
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
