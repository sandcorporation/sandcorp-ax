"""동작 결과 알림 조각마다 초점 자리가 있다(#306) — 없으면 동작 뒤 초점이 문서 처음으로 간다."""

import re
from pathlib import Path

from django.conf import settings

NOTICE = re.compile(
    r"\{% if [\w.]*(?:notice|saved|errors?|alert)(?: or [\w.]+)? %\}\s*"
    r"(?:<div class=\"sc-panel-section\">)?"
    r"(<(?:div|form)\b(?:\{%.*?%\}|[^>])*>)"
)
"""`{% if 결과 %}` 바로 뒤의 알림 여는 태그."""


def test_every_result_notice_can_take_focus() -> None:
    found = {
        f"{path.parent.name}/{path.name}: {tag}"
        for path in Path(settings.BASE_DIR).glob("*/templates/**/*.html")
        for tag in NOTICE.findall(path.read_text(encoding="utf-8"))
        if "sc-alert" in tag
    }
    assert len(found) >= 10, "알림 조각을 못 찾았다"
    bare = sorted(
        t for t in found if 'tabindex="-1"' not in t or not re.search("data-focus|autofocus", t)
    )
    assert not bare, "\n".join(bare)
