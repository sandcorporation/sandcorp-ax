"""막힘 화면: 화면 요청(HTML)에 키트가 JSON 거부로 답하면 앱의 막힘 화면으로 바꾼다.

키트 미들웨어·`require()`·소셜 콜백은 오류 형식(JSON)으로 답한다. API(JSON 요청)는 그대로 둔다.
"""

import json
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import urlencode

from django.conf import settings
from django.http import HttpRequest, HttpResponse
from django.shortcuts import render


@dataclass(frozen=True)
class Block:
    title: str
    reason: str
    action: str
    to_login: bool  # 다음 행동이 다시 로그인이면 참, 아니면 처음 화면


BLOCKS: dict[str, Block] = {
    "unauthenticated": Block(
        "로그인이 필요합니다", "로그인하지 않았습니다.", "로그인", to_login=True
    ),
    "identity_not_linked": Block(
        "연결된 계정이 없습니다",
        "이 계정으로 받은 초대가 없습니다.",
        "초대받은 메일 계정으로 다시 로그인",
        to_login=True,
    ),
    "tenant_forbidden": Block(
        "이 회사 공간을 쓸 수 없습니다",
        "회사 공간이 정지됐거나 이 계정이 그 공간의 직원이 아닙니다.",
        "처음 화면으로",
        to_login=False,
    ),
    "insufficient_scope": Block(
        "권한이 없습니다",
        "이 화면을 열 권한이 없습니다.",
        "처음 화면으로",
        to_login=False,
    ),
}


def _render(request: HttpRequest, code: str, status: int) -> HttpResponse:
    block = BLOCKS[code]
    if block.to_login:
        # 보낸 폼의 주소로 되돌아오면 405 다 — 화면을 연 요청만 그 주소로 돌아온다.
        opened = code == "unauthenticated" and request.method in ("GET", "HEAD")
        back = request.get_full_path() if opened else "/"
        href = f"{settings.LOGIN_URL}?{urlencode({'next': back})}"
    else:
        href = "/"
    # 보낸 폼이 막혔으면(로그아웃·다른 회사 사람으로 바뀜) 저장되지 않았다고 말한다.
    unsaved = request.method not in ("GET", "HEAD")
    # Chrome 은 401 답을 저장하지 않아 보낸 폼의 화면으로 뒤로 가면 `ERR_CACHE_MISS` 가 된다(#414).
    if unsaved and status == 401:
        status = 403
    context = {"blocked": block, "href": href, "code": code, "unsaved": unsaved}
    return render(request, "web/blocked.html", context, status=status)


def login_required_page(request: HttpRequest, status: int) -> HttpResponse:
    return _render(request, "unauthenticated", status)


def wants_page(request: HttpRequest) -> bool:
    """브라우저 화면 요청인가. API 주소·HTML 을 받지 않는 요청(fetch·도우미)은 아니다."""
    if "/api/" in request.path or request.path.startswith("/helper/"):
        return False
    return "text/html" in request.headers.get("Accept", "")


def blocked_code(response: HttpResponse) -> str | None:
    if response.status_code not in (401, 403):
        return None
    if not response.get("Content-Type", "").startswith("application/json"):
        return None
    try:
        code = json.loads(response.content).get("error")
    except ValueError, AttributeError:
        return None
    return code if code in BLOCKS else None


class BlockedPageMiddleware:
    """`AuthenticationMiddleware` 바로 뒤에 둔다(키트 테넌트·스코프 미들웨어 바깥)."""

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        response = self.get_response(request)
        if not wants_page(request):
            return response
        code = blocked_code(response)
        if code is None:
            return response
        if code == "tenant_forbidden" and not request.user.is_authenticated:
            code = "unauthenticated"  # 로그인하지 않은 사람에겐 공간보다 로그인이 먼저다
        return _render(request, code, response.status_code)
