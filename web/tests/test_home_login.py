"""첫 화면 「로그인」으로 들어오면 화면으로 돌아온다(#67).

근본 원인: 키트 소셜 콜백은 시작 때 `next` 가 없으면 `{"status","provider"}` JSON 을 돌려준다
(API 손님용 계약). 첫 화면 로그인 링크는 `next` 없이 시작 주소를 걸었다.
"""

import re
from types import SimpleNamespace
from typing import Any

import pytest
from django.contrib.auth.models import User
from django.test import Client
from sandcorp_kit.auth import social

from accounts.testing import seat

PAGE = {"Accept": "text/html,application/xhtml+xml"}


def _login_href(client: Client) -> str:
    body = client.get("/", headers=PAGE).content.decode()
    found = re.search(r'<a class="sc-btn" href="([^"]+)">로그인</a>', body)
    assert found, "첫 화면에 로그인 링크가 없다"
    return found.group(1).replace("&amp;", "&")


def _round_trip(client: Client, monkeypatch: pytest.MonkeyPatch, href: str, email: str) -> Any:
    """키트 시작·콜백을 지나되 제공자 왕복(바깥 네트워크)만 건너뛴다: 시작이 받은 `next` 가
    콜백의 돌아갈 곳이 된다."""
    seen: dict[str, str] = {}

    def start(request: object, name: str, intent: str, next_url: str) -> str:
        seen["next"] = next_url
        return "https://id.example.test/authorize"

    user = User.objects.get(email=email)
    profile = social.SocialProfile("sandcorp", "sub-1", email, True)
    monkeypatch.setattr(social, "start", start)
    monkeypatch.setattr(
        social,
        "finish",
        lambda *a: SimpleNamespace(
            profile=profile, intent="login", next_url=seen["next"], id_token=""
        ),
    )

    def sign_in(request: object, p: object, id_token: str) -> str:
        client.force_login(user)
        return "ok"

    monkeypatch.setattr(social, "sign_in", sign_in)
    assert client.get(href).status_code == 302
    return client.get("/kit/auth/social/sandcorp/callback/?code=x&state=y", headers=PAGE)


@pytest.mark.django_db
def test_home_login_link_comes_back_to_a_page(monkeypatch: pytest.MonkeyPatch) -> None:
    a = seat("alpha")
    client = Client()
    response = _round_trip(client, monkeypatch, _login_href(client), a.user.email)
    assert response.status_code == 302, response.content
    assert response["Location"] == "/"
    landed = client.get("/", headers=PAGE)
    assert landed.status_code == 302 and landed["Location"] == a.url()
