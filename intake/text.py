"""받은 글과 마스터의 이름을 견주는 도우미."""

from __future__ import annotations

import re


def norm(value: str | None) -> str:
    """빈칸을 없애고 소문자로."""
    return re.sub(r"\s+", "", value or "").lower()
