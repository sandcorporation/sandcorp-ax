"""오류 화면과 헬스."""

import pytest
from django.test import Client, RequestFactory

from web import views


@pytest.mark.django_db
def test_unknown_path_answers_app_404_page(client: Client) -> None:
    response = client.get("/no-such-page/")
    assert response.status_code == 404
    assert "AX 에 없는 주소입니다." in response.content.decode()


@pytest.mark.django_db
def test_healthz_answers_ok(client: Client) -> None:
    response = client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_403_and_500_pages_are_the_app_pages() -> None:
    request = RequestFactory().get("/")
    forbidden = views.forbidden(request, PermissionError())
    error = views.server_error(request)
    assert (forbidden.status_code, error.status_code) == (403, 500)
    assert "이 화면을 열 권한이 없습니다." in forbidden.content.decode()
    assert "AX 가 요청을 처리하지 못했습니다." in error.content.decode()
