"""로그인한 사람에게 나간 화면은 브라우저에 남기지 않는다(#412) — 로그아웃 뒤 뒤로 가기로 되살아나지
않게."""

from collections.abc import Callable

from django.http import HttpRequest
from django.http.response import HttpResponseBase


def _is_page(response: HttpResponseBase) -> bool:
    """화면(HTML)인가. 파일(정적·내려받기)은 아니다."""
    return (
        not response.streaming
        and response.get("Content-Type", "").startswith("text/html")
        and not response.get("Content-Disposition", "").startswith("attachment")
    )


class NoStoreMiddleware:
    """`AuthenticationMiddleware` 바로 뒤, 막힘 화면 바깥에 둔다."""

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponseBase]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponseBase:
        response = self.get_response(request)
        # 500 은 사용자를 읽지 않는다 — DB 가 죽어서 난 것일 수 있다.
        if _is_page(response) and (response.status_code >= 500 or request.user.is_authenticated):
            response["Cache-Control"] = "no-store"
        return response
