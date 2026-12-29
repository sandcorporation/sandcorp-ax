"""로그아웃하고 돌아온 첫 화면의 말(#417). 앱이 아는 것만 말한다 — 인증 서버의 세션을 끝냈는지
모르면 「로그아웃했습니다」라고만 하지 않는다.

인증 서버로 보낼 때 무작위 `state` 를 붙이고(OIDC RP-Initiated Logout), 그 값이 그대로 돌아왔을 때만
끝냈다고 본다. 등록한 돌아올 주소는 건드리지 않는다 — 인증 서버가 그 뒤에 `state` 를 붙여 돌려준다.

세션이 아니라 짧은 쿠키에 둔다. 낡은 CSRF 값으로 온 요청(다른 사이트가 보낸 것일 수 있다)에서
세션을 쓰면 그 사람의 로그인 쿠키를 덮는다.
"""

import hmac
import secrets
from typing import Literal

from django.conf import settings
from django.http import HttpRequest, HttpResponseRedirect
from django.http.response import HttpResponseBase
from sandcorp_kit.auth.end_session import SOCIAL_PREFIX, enabled_providers, provider_logout_url

COOKIE = "ax_left"
STATE_COOKIE = "ax_left_state"
LOGGED_OUT_KEY = "ax_logged_out"
"""이 브라우저에서 로그아웃했다는 세션 표시(#412)."""
_SECONDS = 600  # 인증 서버를 다녀오는 동안

_APP_ENDED = "AX 로그인은 이미 끝나 있었습니다."
_MAY_REMAIN = "로그인 서버에는 로그인이 남아 있을 수 있습니다."


def _keep(response: HttpResponseBase, name: str, value: str) -> None:
    response.set_cookie(
        name,
        value,
        max_age=_SECONDS,
        secure=settings.SESSION_COOKIE_SECURE,
        httponly=True,
        samesite="Lax",
    )


def provider_url() -> str | None:
    """앱 로그인이 이미 끝난 사람을 보낼 인증 서버 주소 — 누구였는지 몰라 ID 토큰 힌트가 없다.
    인증 서버에 로그인이 남았으면 거기서 확인을 받고, 없으면 바로 돌려보낸다."""
    names = list(enabled_providers())
    if len(names) != 1:
        return None
    return provider_logout_url(None, f"{SOCIAL_PREFIX}{names[0]}", "")


def leave(end_session: str | None, kind: Literal["app", "ended"]) -> HttpResponseRedirect:
    """로그아웃한 사람을 인증 서버(있으면)나 첫 화면으로 보낸다. `app` 앱 세션을 지웠다 · `ended`
    누르기 전에 끝나 있었다. 어느 쪽이든 인증 서버는 돌아오기 전까지 모른다."""
    state = secrets.token_urlsafe(16) if end_session else ""
    target = f"{end_session}&state={state}" if end_session else "/"
    response = HttpResponseRedirect(target, status=303)
    response["Cache-Control"] = "no-store"
    _keep(response, COOKIE, kind)
    if state:
        _keep(response, STATE_COOKIE, state)
    else:
        response.delete_cookie(STATE_COOKIE, samesite="Lax")
    return response


def returned(request: HttpRequest) -> HttpResponseRedirect:
    """`state` 를 달고 돌아온 첫 화면. 값은 주소에 남기지 않는다."""
    response = HttpResponseRedirect("/", status=303)
    sent = request.COOKIES.get(STATE_COOKIE, "")
    if sent and hmac.compare_digest(request.GET["state"].encode(), sent.encode()):
        _keep(response, COOKIE, "done")
        response.delete_cookie(STATE_COOKIE, samesite="Lax")
    return response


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
