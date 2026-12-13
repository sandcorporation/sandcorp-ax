"""화면·API 의 문지기. 테넌트 문맥은 키트 미들웨어가 `/t/<slug>/` 로 연다."""

from collections.abc import Callable
from functools import wraps
from typing import Concatenate

from django.conf import settings
from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied
from django.http import HttpRequest, HttpResponse
from sandcorp_kit.core.errors import Unauthenticated
from sandcorp_kit.perm.check import current_principal, require

from accounts import members

type View[**P] = Callable[Concatenate[HttpRequest, P], HttpResponse]

LOGGED_OUT_KEY = "ax_logged_out"
"""이 브라우저에서 로그아웃했다는 세션 표시(#412)."""


def ask_to_log_in(request: HttpRequest, back: str) -> HttpResponse:
    """로그인하지 않은 요청. 이 브라우저에서 로그아웃한 뒤면 로그인 시작으로 곧장 보내지
    않고 「로그인이 필요합니다」 화면을 낸다 — 인증 서버 세션이 남아 있으면 묻지 않고 같은 계정이
    다시 들어온다."""
    if not request.session.get(LOGGED_OUT_KEY):
        return redirect_to_login(back, settings.LOGIN_URL)
    raise Unauthenticated("로그인이 필요하다")


def member_page[**P](scope: str) -> Callable[[View[P]], View[P]]:
    """직원 화면: 로그인 안 했으면 로그인으로, 스코프가 없으면 403."""

    def decorate(view: View[P]) -> View[P]:
        @wraps(view)
        def guarded(request: HttpRequest, /, *args: P.args, **kwargs: P.kwargs) -> HttpResponse:
            if not request.user.is_authenticated:
                return ask_to_log_in(request, request.get_full_path())
            require(current_principal(request), scope)
            return view(request, *args, **kwargs)

        return guarded

    return decorate


def member_api[**P](scope: str) -> Callable[[View[P]], View[P]]:
    """직원 API: 로그인 없으면 401, 스코프가 없으면 403(키트 오류 형식).

    답에는 주문 글이 든다 — 브라우저에 남기지 않는다(로그아웃 뒤 뒤로 가기)."""

    def decorate(view: View[P]) -> View[P]:
        @wraps(view)
        def guarded(request: HttpRequest, /, *args: P.args, **kwargs: P.kwargs) -> HttpResponse:
            require(current_principal(request), scope)
            response = view(request, *args, **kwargs)
            response["Cache-Control"] = "no-store"
            return response

        return guarded

    return decorate


def operator_page[**P](view: View[P]) -> View[P]:
    """운영자 화면: 로그인 메일이 지금 운영자 목록에 있어야 한다(첫 로그인 때 켠 값은 안 믿는다)."""

    @wraps(view)
    def guarded(request: HttpRequest, /, *args: P.args, **kwargs: P.kwargs) -> HttpResponse:
        if not request.user.is_authenticated:
            return ask_to_log_in(request, request.get_full_path())
        if not members.is_operator(request.user):
            raise PermissionDenied
        return view(request, *args, **kwargs)

    return guarded
