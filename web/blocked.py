"""막힘 화면: 화면 요청(HTML)에 키트가 JSON 거부로 답하면 앱의 막힘 화면으로 바꾼다.

키트 미들웨어·`require()`·소셜 로그인은 오류 형식(JSON)으로 답한다. API(JSON 요청)는 그대로 둔다.

소셜 로그인 길은 어떤 거부든 화면이 되고 거기서 다시 로그인한다(#418). 처음 가려던 곳은 시작할
때 그 시도의 `state` 를 열쇠로 앱이 세션에 적어 둔다 — 키트는 콜백을 검사하기 전에 시도를 지우고,
거절된 콜백 주소의 `next` 는 믿지 않는다. 탭마다 `state` 가 달라 남의 탭 주소로 가지 않는다.
"""

import json
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import parse_qsl, urlencode, urlsplit

from django.conf import settings
from django.http import HttpRequest, HttpResponse
from django.shortcuts import render
from sandcorp_kit.core.redirect import safe_next

SOCIAL_PATH = "/kit/auth/social/"
NEXT_KEY = "ax_login_next"
"""{시작한 `state`: 가려던 곳} — 최근 것만."""
NEXT_KEPT = 5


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


def _failed(reason: str) -> Block:
    return Block("로그인하지 못했습니다", reason, "다시 로그인", to_login=True)


LOGIN_FAILED = _failed("로그인을 마치지 못했습니다.")
# 키트가 본문 `reason` 에 싣는 단계 이름 → 사람이 읽는 까닭. 이름 자체는 화면에 내지 않는다.
LOGIN_FAILED_BY_REASON: dict[str, Block] = {
    "expired": _failed("로그인을 시작한 뒤 시간이 너무 지났습니다."),
    # 제공자가 `error=` 로 돌려보낸 것 — 사람이 거절했는지 제공자 오류인지는 모른다.
    "denied": _failed("로그인 서버가 로그인을 허락하지 않았습니다."),
    "discovery": _failed("로그인 서버에 연결하지 못했습니다. 잠시 뒤 다시 시도하세요."),
}


def _render(
    request: HttpRequest, code: str, block: Block, status: int, back: str = "/"
) -> HttpResponse:
    if block.to_login:
        # 보낸 폼의 주소로 되돌아오면 405 다 — 화면을 연 요청만 그 주소로 돌아온다.
        if code == "unauthenticated" and request.method in ("GET", "HEAD"):
            back = request.get_full_path()
        href = f"{settings.LOGIN_URL}?{urlencode({'next': back})}"
    else:
        href = "/"
    # 보낸 폼이 막혔으면(로그아웃·다른 회사 사람으로 바뀜) 저장되지 않았다고 말한다.
    unsaved = request.method not in ("GET", "HEAD")
    # Chrome 은 401 답을 저장하지 않아 보낸 폼의 화면으로 뒤로 가면 `ERR_CACHE_MISS` 가 된다(#414).
    if unsaved and status == 401:
        status = 403
    context = {
        "blocked": block,
        "href": href,
        "code": code,
        "unsaved": unsaved,
        "status": status,
        "neutral": block.to_login,
    }
    return render(request, "web/blocked.html", context, status=status)


def login_required_page(request: HttpRequest, status: int) -> HttpResponse:
    return _render(request, "unauthenticated", BLOCKS["unauthenticated"], status)


def wants_page(request: HttpRequest) -> bool:
    """브라우저 화면 요청인가. API 주소·HTML 을 받지 않는 요청(fetch·도우미)은 아니다."""
    if "/api/" in request.path or request.path.startswith("/helper/"):
        return False
    return "text/html" in request.headers.get("Accept", "")


def _error_body(response: HttpResponse) -> dict[str, object] | None:
    """거부 응답의 오류 형식 본문. 거부가 아니거나 JSON 이 아니면 None."""
    if response.status_code < 400:
        return None
    if not response.get("Content-Type", "").startswith("application/json"):
        return None
    try:
        body = json.loads(response.content)
    except ValueError:
        return None
    return body if isinstance(body, dict) else None


def blocked_code(response: HttpResponse) -> str | None:
    if response.status_code not in (401, 403):
        return None
    body = _error_body(response)
    code = str(body.get("error")) if body else ""
    return code if code in BLOCKS else None


def _remember_next(request: HttpRequest, response: HttpResponse) -> None:
    """시작 응답(제공자로 보내는 302)의 `state` 에 이 탭이 가려던 곳을 단다."""
    state = dict(parse_qsl(urlsplit(response.get("Location", "")).query)).get("state")
    if not state:
        return
    kept = dict(request.session.get(NEXT_KEY, {}))
    kept[state] = safe_next(request.GET.get("next", ""), "/")
    request.session[NEXT_KEY] = dict(list(kept.items())[-NEXT_KEPT:])


def _social_refusal(request: HttpRequest, response: HttpResponse) -> HttpResponse | None:
    """소셜 시작·콜백의 거부를 다시 로그인할 수 있는 화면으로. 거부가 아니면 None."""
    body = _error_body(response)
    if body is None:
        return None
    if body.get("error") == "identity_not_linked":
        code, block = "identity_not_linked", BLOCKS["identity_not_linked"]
    else:
        code = "login_failed"
        block = LOGIN_FAILED_BY_REASON.get(str(body.get("reason")), LOGIN_FAILED)
    if request.path.endswith("/start/"):
        back = safe_next(request.GET.get("next", ""), "/")
    else:  # 콜백 주소의 `state` 는 찾는 열쇠로만 쓴다
        back = request.session.get(NEXT_KEY, {}).get(request.GET.get("state", ""), "/")
    return _render(request, code, block, response.status_code, back)


class BlockedPageMiddleware:
    """`AuthenticationMiddleware` 바로 뒤에 둔다(키트 테넌트·스코프 미들웨어 바깥)."""

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        response = self.get_response(request)
        social = request.path.startswith(SOCIAL_PATH)
        if social and request.path.endswith("/start/"):
            _remember_next(request, response)
        if not wants_page(request):
            return response
        if social:
            return _social_refusal(request, response) or response
        code = blocked_code(response)
        if code is None:
            return response
        if code == "tenant_forbidden" and not request.user.is_authenticated:
            code = "unauthenticated"  # 로그인하지 않은 사람에겐 공간보다 로그인이 먼저다
        return _render(request, code, BLOCKS[code], response.status_code)
