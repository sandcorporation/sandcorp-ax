"""다음 화면에 한 번 띄우는 알림(세션). 띄우는 것은 화면 틀(`web/app.html`)과 업무 공간 목록."""

from __future__ import annotations

from django.http import HttpRequest

NOTICE_KEY = "ax_notice"


def notify(
    request: HttpRequest,
    text: str,
    undo: str = "",
    focus: bool | str = False,
    reopen: int = 0,
    link: tuple[str, str] | None = None,
) -> None:
    """다음 화면에 한 번 띄울 알림. `undo` 는 되살릴 건 id, `reopen` 은 처리함을 되돌릴 넘길 일 id,
    `link` 는 (글, 주소)로 알림에 붙는 길, `focus` 면 다음 화면이 초점을 옮긴다
    (글이면 옮길 자리 이름 — 화면이 `data-focus` 를 단다)."""
    request.session[NOTICE_KEY] = {
        "text": text,
        "undo": undo,
        "focus": focus,
        "reopen": reopen,
        "link": link,
    }
