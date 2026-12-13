"""로그아웃하고 돌아온 첫 화면의 말(#417). 앱이 아는 것만 말한다 — 인증 서버의 세션을 끝냈는지
모르면 「로그아웃했습니다」라고만 하지 않는다.

세션이 아니라 짧은 쿠키에 둔다. 낡은 CSRF 값으로 온 요청(다른 사이트가 보낸 것일 수 있다)에서
세션을 쓰면 그 사람의 로그인 쿠키를 덮는다.
"""

from typing import Literal

from django.conf import settings
from django.http import HttpRequest
from django.http.response import HttpResponseBase
from sandcorp_kit.auth.end_session import enabled_providers

COOKIE = "ax_left"
_SECONDS = 600  # 인증 서버를 다녀오는 동안

type Kind = Literal["done", "app", "ended"]

_APP_ENDED = "AX 로그인은 이미 끝나 있었습니다."
_MAY_REMAIN = "로그인 서버에는 로그인이 남아 있을 수 있습니다."


def leave(response: HttpResponseBase, kind: Kind) -> None:
    """`done` 인증 서버로도 보냈다 · `app` 앱 세션만 지웠다 · `ended` 누르기 전에 끝나 있었다."""
    response.set_cookie(
        COOKIE,
        kind,
        max_age=_SECONDS,
        secure=settings.SESSION_COOKIE_SECURE,
        httponly=True,
        samesite="Lax",
    )


def said(request: HttpRequest) -> str:
    kind = request.COOKIES.get(COOKIE)
    if kind == "done":
        return "로그아웃했습니다."
    if kind == "app":
        return f"AX에서 로그아웃했습니다. {_MAY_REMAIN}"
    if kind != "ended":
        return ""
    text = f"{_APP_ENDED} {_MAY_REMAIN}"
    # 인증 서버까지 로그아웃하는 배포에서만 — 로그인한 화면의 [로그아웃]이 거기까지 끝낸다.
    return f"{text} 끝내려면 로그인한 뒤 다시 로그아웃하세요." if enabled_providers() else text
