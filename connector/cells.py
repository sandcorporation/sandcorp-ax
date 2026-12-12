"""사본 줄의 값 맞추기. `normalize` 는 도우미·파일 사본 모두, `from_file` 은 파일 값만."""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import date, datetime, time
from typing import Any

from connector.common_model import FIELDS

ALIASES = "aliases"
CODE_FIELDS = ("code", "customer_code")
_WHOLE_FLOAT = re.compile(r"(\d+)\.0+")
_COMMA_NUMBER = re.compile(r"[+-]?\d{1,3}(,\d{3})+(\.\d+)?")
_NUMBER = re.compile(r"[+-]?(\d+(\.\d*)?|\.\d+)")
_DATE = re.compile(r"(\d{4})\s?[-./]\s?(\d{1,2})\s?[-./]\s?(\d{1,2})\.?(\s.*|T.*)?")
_SPLIT = re.compile(r"[,\r\n]+")


class Unreadable(ValueError):
    """읽을 수 없는 칸 값 — 메시지가 화면에 보일 글이다."""


def code(value: Any) -> Any:
    """숫자로 읽힌 코드(1001·1001.0·「1001.0」) → 「1001」. 그 밖의 값은 그대로."""
    if isinstance(value, int | float) and not isinstance(value, bool) and value == int(value):
        return str(int(value))
    if isinstance(value, str) and (found := _WHOLE_FLOAT.fullmatch(value.strip())):
        return found[1]
    return value


def aliases(value: Any) -> list[str]:
    """다른 이름 칸 → 쉼표·줄바꿈으로 나눈 목록."""
    if value is None:
        return []
    parts = value if isinstance(value, list | tuple) else _SPLIT.split(str(code(value)))
    return [text for part in parts if (text := str(part).strip())]


def normalize(values: Mapping[str, Any]) -> dict[str, Any]:
    out = dict(values)
    for name in CODE_FIELDS:
        if name in out:
            out[name] = code(out[name])
    if ALIASES in out:
        out[ALIASES] = aliases(out[ALIASES])
    return out


def _day(found: re.Match[str]) -> str | None:
    try:
        return date(int(found[1]), int(found[2]), int(found[3])).isoformat()
    except ValueError:
        return None


def uncomma(text: str) -> str:
    """천 단위 쉼표 수(「12,000」)면 쉼표를 뺀다. 그 밖의 글은 그대로."""
    return text.replace(",", "") if _COMMA_NUMBER.fullmatch(text) else text


def _cell(value: Any, kind: str) -> Any:
    if isinstance(value, datetime):
        day = value.date().isoformat()
        return day if value.time() == time() else f"{day} {value:%H:%M}"
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, time):
        return f"{value:%H:%M}"
    if not isinstance(value, str):
        return value
    text = value.strip()
    if not text:
        return None
    if _COMMA_NUMBER.fullmatch(text):
        text = uncomma(text)
    elif kind != "number" or not _NUMBER.fullmatch(text):
        return text
    return float(text) if "." in text else int(text)


def file_key(value: Any) -> str:
    """파일의 id 칸 값 → 줄 id(빈 칸은 빈 글)."""
    found = _cell(value, "")
    return "" if found is None else str(code(found)).strip()


def from_file(sheet: str, values: Mapping[str, Any]) -> dict[str, Any]:
    """파일의 줄 값: 쉼표 숫자 → 수, 빈 칸 → 빈 값, 날짜 → ISO 글. 못 읽으면 `Unreadable`."""
    fields = {f.name: f for f in FIELDS.get(sheet, ())}
    out: dict[str, Any] = {}
    for name, raw in values.items():
        if name == ALIASES:  # 쉼표가 나눔표다
            out[name] = raw
            continue
        found = fields.get(name)
        kind, label = (found.type, found.label) if found else ("", name)
        value = _cell(raw, kind)
        if value is not None:
            if kind == "number" and (isinstance(value, bool) or not isinstance(value, int | float)):
                raise Unreadable(f"{label}: 수가 아닌 값 「{value}」")
            if kind in ("date", "soft_date"):
                day = _DATE.fullmatch(str(value))
                iso = _day(day) if day else None
                if iso is not None:
                    value = iso
                elif kind == "date" or not isinstance(value, str):
                    # `soft_date`(배송일)는 「내일」 같은 글도 그대로 둔다(도우미 사본과 같게).
                    raise Unreadable(f"{label}: 날짜가 아닌 값 「{value}」")
        out[name] = value
    return out
