"""화면·API 의 문지기. 테넌트 문맥은 키트 미들웨어가 `/t/<slug>/` 로 연다."""

from collections.abc import Callable
from functools import wraps
from typing import Concatenate

from django.conf import settings
from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied
from django.http import HttpRequest, HttpResponse
from sandcorp_kit.perm.check import current_principal, require

type View[**P] = Callable[Concatenate[HttpRequest, P], HttpResponse]


def member_page[**P](scope: str) -> Callable[[View[P]], View[P]]:
    """직원 화면: 로그인 안 했으면 로그인으로, 스코프가 없으면 403."""

    def decorate(view: View[P]) -> View[P]:
        @wraps(view)
        def guarded(request: HttpRequest, /, *args: P.args, **kwargs: P.kwargs) -> HttpResponse:
            if not request.user.is_authenticated:
                return redirect_to_login(request.get_full_path(), settings.LOGIN_URL)
            require(current_principal(request), scope)
            return view(request, *args, **kwargs)

        return guarded

    return decorate


def member_api[**P](scope: str) -> Callable[[View[P]], View[P]]:
    """직원 API: 로그인 없으면 401, 스코프가 없으면 403(키트 오류 형식)."""

    def decorate(view: View[P]) -> View[P]:
        @wraps(view)
        def guarded(request: HttpRequest, /, *args: P.args, **kwargs: P.kwargs) -> HttpResponse:
            require(current_principal(request), scope)
            return view(request, *args, **kwargs)

        return guarded

    return decorate


def operator_page[**P](view: View[P]) -> View[P]:
    @wraps(view)
    def guarded(request: HttpRequest, /, *args: P.args, **kwargs: P.kwargs) -> HttpResponse:
        if not request.user.is_authenticated:
            return redirect_to_login(request.get_full_path(), settings.LOGIN_URL)
        if not getattr(request.user, "is_staff", False):
            raise PermissionDenied
        return view(request, *args, **kwargs)

    return guarded
