"""오류 화면(config/urls.py 의 handler403·404·500)."""

from django.http import HttpRequest, HttpResponse
from django.shortcuts import render
from django.template import loader


def forbidden(request: HttpRequest, exception: Exception | None = None) -> HttpResponse:
    return render(request, "web/403.html", status=403)


def not_found(request: HttpRequest, exception: Exception | None = None) -> HttpResponse:
    return render(request, "web/404.html", status=404)


def server_error(request: HttpRequest) -> HttpResponse:
    # 템플릿 문맥 처리기·요청 상태에 기대지 않는다 — 오류 중에도 그려져야 한다.
    return HttpResponse(loader.render_to_string("web/500.html"), status=500)
