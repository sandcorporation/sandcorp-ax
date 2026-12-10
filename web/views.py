"""정적 파일과 오류 화면(config/urls.py 의 handler403·404·500)."""

from pathlib import Path

from django.http import HttpRequest, HttpResponse
from django.http.response import HttpResponseBase
from django.shortcuts import render
from django.template import loader
from django.views import static as django_static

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


def server_error(request: HttpRequest) -> HttpResponse:
    # 템플릿 문맥 처리기·요청 상태에 기대지 않는다 — 오류 중에도 그려져야 한다.
    return HttpResponse(loader.render_to_string("web/500.html"), status=500)
