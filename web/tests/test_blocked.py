"""화면 요청에 온 키트 거부는 앱의 막힘 화면으로, API 는 JSON 그대로(#27)."""

from types import SimpleNamespace
from typing import Any

import pytest
from django.test import Client
from sandcorp_kit.auth import social
from sandcorp_kit.core.models import Tenant

from accounts.models import Invite
from accounts.testing import seat

PAGE = {"Accept": "text/html,application/xhtml+xml"}


def _page(response: Any, status: int, code: str) -> str:
    assert response.status_code == status
    assert response["Content-Type"].startswith("text/html")
    body: str = response.content.decode()
    assert f'data-blocked="{code}"' in body
    return body


@pytest.mark.django_db
def test_signed_out_person_on_closed_space_gets_login_page() -> None:
    a = seat("alpha")
    Tenant.objects.filter(pk=a.tenant.pk).update(status=Tenant.Status.SUSPENDED)
    body = _page(Client().get(a.url(), headers=PAGE), 403, "unauthenticated")
    assert "로그인이 필요합니다" in body
    assert "/kit/auth/social/sandcorp/start/?next=%2Ft%2Falpha%2F" in body


@pytest.mark.django_db
def test_unlinked_account_gets_page_with_relogin(
    client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    profile = social.SocialProfile("sandcorp", "sub-x", "stranger@example.test", True)
    monkeypatch.setattr(
        social,
        "finish",
        lambda *a: SimpleNamespace(profile=profile, intent="login", next_url="", id_token=""),
    )
    response = client.get("/kit/auth/social/sandcorp/callback/?code=x&state=y", headers=PAGE)
    body = _page(response, 401, "identity_not_linked")
    assert "연결된 계정이 없습니다" in body
    assert "초대받은 메일 계정으로 다시 로그인" in body


@pytest.mark.django_db
def test_suspended_tenant_gets_page_with_home_link() -> None:
    a = seat("alpha")
    Tenant.objects.filter(pk=a.tenant.pk).update(status=Tenant.Status.SUSPENDED)
    body = _page(a.client.get(a.url(), headers=PAGE), 403, "tenant_forbidden")
    assert "이 회사 공간을 쓸 수 없습니다" in body
    assert 'href="/">처음 화면으로</a>' in body


@pytest.mark.django_db
def test_staff_without_scope_gets_page_with_home_link() -> None:
    staff = seat("alpha", role=Invite.Role.STAFF)
    body = _page(staff.client.get(staff.url("report/"), headers=PAGE), 403, "insufficient_scope")
    assert "이 화면을 열 권한이 없습니다." in body
    assert 'href="/">처음 화면으로</a>' in body


@pytest.mark.django_db
def test_api_requests_keep_json() -> None:
    staff = seat("alpha", role=Invite.Role.STAFF)
    response = staff.client.get(staff.url("report/"), headers={"Accept": "application/json"})
    assert response.json()["error"] == "insufficient_scope"
    signed_out = Client().get(staff.url("api/messages"), headers=PAGE)
    assert signed_out.json()["error"] == "unauthenticated"
