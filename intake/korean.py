"""받침에 맞는 조사. 한글뿐 아니라 끝이 숫자·영문자인 코드(`C017`)도 읽는 소리로 가른다."""

from __future__ import annotations

# 받침이 있는 숫자·영문자(읽는 소리의 끝): 0 영·1 일·3 삼·6 육·7 칠·8 팔, L 엘·M 엠·N 엔·R 알
# (F 에프·H 에이치 …는 받침 없음으로 둔다 — 코드에 쓰는 글자만 맞춘다)
_TAIL_ON = {
    "0": 21,
    "1": 8,
    "3": 16,
    "6": 1,
    "7": 8,
    "8": 8,
    "L": 8,
    "M": 16,
    "N": 4,
    "R": 8,
}


def tail(word: str) -> int:
    """끝소리의 받침 번호(0 이 받침 없음, 8 이 ㄹ)."""
    last = word.strip()[-1:].upper()
    if "가" <= last <= "힣":
        return (ord(last) - 0xAC00) % 28
    return _TAIL_ON.get(last, 0)


def ro(word: str) -> str:
    """「(으)로」 — 받침이 없거나 ㄹ이면 「로」."""
    return "로" if tail(word) in (0, 8) else "으로"


def eun(word: str) -> str:
    return "은" if tail(word) else "는"


def i(word: str) -> str:
    return "이" if tail(word) else "가"


def eul(word: str) -> str:
    return "을" if tail(word) else "를"


def gwa(word: str) -> str:
    return "과" if tail(word) else "와"
