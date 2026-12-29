"""정적 파일, 로그아웃, 오류 화면(config/urls.py 의 handler403·404·500)."""

from pathlib import Path

from django.http import HttpRequest, HttpResponse
from django.http.response import HttpResponseBase
from django.shortcuts import render
from django.template import loader
from django.urls import reverse
from django.views import csrf as django_csrf
from django.views import static as django_static
from django.views.decorators.http import require_POST
from sandcorp_kit.auth import session

from web import logout_notice
from web.blocked import login_required_page, wants_page

ROOT = Path(__file__).resolve().parent / "static"
DESIGN = "design/"  # 판 번호가 든 경로 — 바뀌지 않는다


def static(request: HttpRequest, path: str) -> HttpResponseBase:
    """`web/static` 아래 파일. 디자인 시스템은 판 경로라 오래 두고, 나머지는 매번 확인한다."""
    response = django_static.serve(request, path, document_root=str(ROOT))
    if path.startswith(DESIGN):
        response["Cache-Control"] = "public, max-age=31536000, immutable"
    else:
        response["Cache-Control"] = "no-cache"
    return response


def forbidden(request: HttpRequest, exception: Exception | None = None) -> HttpResponse:
    return render(request, "web/403.html", status=403)


def not_found(request: HttpRequest, exception: Exception | None = None) -> HttpResponse:
    return render(request, "web/404.html", status=404)


def csrf_failed(request: HttpRequest, reason: str = "") -> HttpResponse:
    """낡은 CSRF 값 — 아무것도 하지 않고, 지금 로그인 상태에서 이어 갈 화면을 낸다."""
    if not wants_page(request):
        return django_csrf.csrf_failure(request, reason=reason)
    leaving = request.path == reverse("logout")
    if not request.user.is_authenticated:
        if leaving:  # 이미 나간 사람 — 힌트 없이 보내면 인증 서버가 확인을 받는다
            return logout_notice.leave(logout_notice.provider_url(), "ended")
        return login_required_page(request, status=403)
    return render(request, "web/stale.html", {"leaving": leaving}, status=403)


@require_POST
def log_out(request: HttpRequest) -> HttpResponse:
    """AX 세션을 지우고, 인증 서버의 세션도 끝낼 주소가 있으면 그리로, 없으면 첫 화면으로.
    이미 나간 뒤(다른 탭·세션 만료)에 눌러도 인증 서버에는 묻고 온다.

    인증 서버 주소에는 ID 토큰이 든다 — 응답의 Location 말고는 어디에도 남기지 않는다."""
    was_logged_in = request.user.is_authenticated
    end_session = session.logout(request) if was_logged_in else logout_notice.provider_url()
    request.session[logout_notice.LOGGED_OUT_KEY] = True
    return logout_notice.leave(end_session, "app" if was_logged_in else "ended")


def server_error(request: HttpRequest) -> HttpResponse:
    # 템플릿 문맥 처리기·요청 상태에 기대지 않는다 — 오류 중에도 그려져야 한다.
    return HttpResponse(loader.render_to_string("web/500.html"), status=500)
