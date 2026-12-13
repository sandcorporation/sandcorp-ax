"""로그인 표시(#412) — 로그아웃했거나 사람이 바뀐 뒤 브라우저가 되살린 화면을 버리게 한다.

로그인마다 새 무작위 값을 세션에 두고, 같은 값을 스크립트가 읽는 쿠키와 화면 HTML 에 넣는다.
`web/base.html` 의 스크립트가 표시가 바뀐 것을 알려 보존 화면을 버리게 하고,
그래도 되살아난 화면에서는 둘을 견준다. 화면을 `no-store` 로 두지 않는다 —
뒤로 가기에 고치던 값이 사라지고 POST 응답 화면이 「양식 다시 제출」이 된다.
"""

from __future__ import annotations

import secrets
from collections.abc import Callable

from django.conf import settings
from django.http import HttpRequest
from django.http.response import HttpResponseBase

NAME = "ax_login_mark"
"""세션 키이자 쿠키 이름."""


def renew(request: HttpRequest | None, **_: object) -> None:
    """`user_logged_in` — 같은 사람이 다시 로그인해도 새 값."""
    if request is not None and hasattr(request, "session"):
        request.session[NAME] = secrets.token_urlsafe(16)


def context(request: HttpRequest) -> dict[str, str]:
    """화면에 싣는 값 — 로그인한 사람의 화면에만. 표시 없이 로그인해 둔 세션은 여기서 받는다."""
    user = getattr(request, "user", None)  # 인증 미들웨어 앞에서 그리는 오류 화면
    if user is None or not user.is_authenticated:
        return {}
    if not request.session.get(NAME):
        renew(request)
    return {"login_mark": str(request.session[NAME])}


class LoginMarkMiddleware:
    """로그인한 동안 표시 쿠키를 두고, 로그인 안 한 응답에서는 지운다.

    SessionMiddleware 바깥에 둔다 — 세션·CSRF 가 붙인 `Vary` 를 볼 수 있어야 한다.
    """

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponseBase]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponseBase:
        response = self.get_response(request)
        # 500 은 DB 가 없을 수 있다. 정적 파일·JSON 을 읽는 요청은 세션을 건드리지 않는다.
        page = response.get("Content-Type", "").startswith("text/html")
        if response.status_code >= 500 or (request.method in ("GET", "HEAD") and not page):
            return response
        user = getattr(request, "user", None)
        if user is None:  # 로그인 확인 전에 끝난 요청
            return response
        if not user.is_authenticated:
            if NAME in request.COOKIES:
                response.delete_cookie(NAME, samesite="Lax")
            return response
        mark = request.session.get(NAME)
        if mark and request.COOKIES.get(NAME) != mark:
            response.set_cookie(
                NAME,
                mark,
                # 세션 쿠키와 같은 수명 — 세션이 끝난 뒤 표시만 남지 않게.
                max_age=None
                if settings.SESSION_EXPIRE_AT_BROWSER_CLOSE
                else settings.SESSION_COOKIE_AGE,
                secure=settings.SESSION_COOKIE_SECURE,
                samesite="Lax",
            )
        if page and request.method == "POST":
            _reopenable(response)
        return response


def _reopenable(response: HttpResponseBase) -> None:
    """POST 응답 화면은 뒤로 가기에 브라우저가 저장본으로만 다시 그린다. `Vary: Cookie` 가 있으면
    로그아웃 뒤 저장본을 못 써서 「양식 다시 제출」이 뜬다 — 저장본을 열게 해야 화면의 스크립트가
    첫 화면으로 옮긴다. POST 응답은 다른 요청에 재사용되지 않는다."""
    varies = [v.strip() for v in response.get("Vary", "").split(",") if v.strip()]
    if kept := [v for v in varies if v.lower() != "cookie"]:
        response["Vary"] = ", ".join(kept)
    elif varies:
        del response["Vary"]
