"""환경 변수 읽기. 빈 값은 없는 것과 같다."""

import os


def text(name: str, default: str = "") -> str:
    return os.environ.get(name, "").strip() or default


def flag(name: str) -> bool:
    return text(name) == "1"


def items(name: str) -> list[str]:
    """쉼표로 나눈 목록."""
    return [part.strip() for part in text(name).split(",") if part.strip()]
