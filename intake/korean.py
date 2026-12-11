"""받침에 맞는 조사."""

from __future__ import annotations


def ro(word: str) -> str:
    """「(으)로」 — 받침이 없거나 ㄹ이면 「로」."""
    last = ord(word[-1]) - 0xAC00 if word else -1
    tail = last % 28 if 0 <= last < 11172 else 0
    return "로" if tail in (0, 8) else "으로"
