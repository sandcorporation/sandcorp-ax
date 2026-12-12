"""입력 폼은 브라우저의 폼 값 되살리기를 끈다(#388·#390): 뒤로 가면 Chrome 이 앞 화면에서
넣은 값을 지금 화면의 같은 차례 칸(다른 줄·다른 건)에 넣는다."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FORM = re.compile(r"<form\b(?:{%.*?%}|{{.*?}}|[^>])*>")


def test_every_post_form_turns_form_restoration_off() -> None:
    restored = [
        f"{path.relative_to(ROOT)}:{text.count(chr(10), 0, tag.start()) + 1}"
        for path in sorted(ROOT.glob("*/templates/**/*.html"))
        for text in [path.read_text()]
        for tag in FORM.finditer(text)
        if 'method="post"' in tag[0] and 'autocomplete="off"' not in tag[0]
    ]
    assert restored == []
