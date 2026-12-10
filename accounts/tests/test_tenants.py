"""운영자가 테넌트·첫 관리자를 만들고, 초대받은 메일로 첫 로그인하면 그 테넌트 직원이 된다."""

import pytest
from django.contrib.auth.models import User
from django.test import Client
from sandcorp_kit.auth.social import SocialProfile
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Membership, Tenant
from sandcorp_kit.perm.roles import role_keys

from accounts import members
from accounts.models import Invite


def _profile(email: str, *, verified: bool = True) -> SocialProfile:
    return SocialProfile(
        "sandcorp", f"sub-{email}", email, verified, issuer="https://idp.example.test"
    )


def _operator(client: Client) -> User:
    user = User.objects.create(username="ops@example.test", email="ops@example.test", is_staff=True)
    client.force_login(user)
    return user


@pytest.mark.django_db
def test_operator_creates_tenant_with_first_admin_invite(client: Client) -> None:
    _operator(client)
    response = client.post(
        "/ops/tenants/",
        {"name": "가람 농자재", "slug": "garam", "admin_email": "Boss@Garam.example.test"},
    )
    assert response.status_code == 303
    tenant = Tenant.objects.get(slug="garam")
    with with_tenant(tenant):
        invite = Invite.objects.get()
    assert (invite.email, invite.role, invite.accepted_at) == (
        "boss@garam.example.test",
        "owner",
        None,
    )
    assert "가람 농자재" in client.get("/ops/tenants/").content.decode()


@pytest.mark.django_db
def test_tenant_slug_must_be_new(client: Client) -> None:
    _operator(client)
    Tenant.objects.create(slug="garam", name="가람")
    response = client.post(
        "/ops/tenants/", {"name": "또", "slug": "garam", "admin_email": "a@example.test"}
    )
    assert response.status_code == 200
    assert "이미 있는 주소 이름입니다." in response.content.decode()


@pytest.mark.django_db
def test_non_operator_cannot_open_tenant_admin(client: Client) -> None:
    user = User.objects.create(username="x@example.test")
    client.force_login(user)
    assert client.get("/ops/tenants/").status_code == 403
    assert Client().get("/ops/tenants/").status_code == 302


@pytest.mark.django_db
def test_first_login_with_invited_verified_email_joins_that_tenant() -> None:
    tenant = members.create_tenant(
        slug="garam", name="가람", admin_email="boss@garam.example.test", by=None
    )
    user = members.on_first_social_login(_profile("Boss@garam.example.test"))
    assert user is not None and user.email == "boss@garam.example.test"
    membership = Membership.objects.get(user=user)
    assert (membership.tenant_id, membership.status) == (tenant.pk, "active")
    assert role_keys(membership) == ["owner"]
    assert members.active_tenants(user) == [tenant]


@pytest.mark.django_db
def test_first_login_refused_without_invite_or_verified_email() -> None:
    members.create_tenant(slug="garam", name="가람", admin_email="boss@garam.example.test", by=None)
    assert (
        members.on_first_social_login(_profile("boss@garam.example.test", verified=False)) is None
    )
    assert members.on_first_social_login(_profile("stranger@example.test")) is None
    assert not User.objects.filter(email="stranger@example.test").exists()
    assert not Membership.objects.filter(status=Membership.Status.ACTIVE).exists()


@pytest.mark.django_db
def test_operator_email_gets_staff_account(settings: object) -> None:
    setattr(settings, "AX_OPERATOR_EMAILS", ["ops@example.test"])  # noqa: B010
    user = members.on_first_social_login(_profile("ops@example.test"))
    assert user is not None and user.is_staff
    assert not Membership.objects.exists()


@pytest.mark.django_db
def test_home_sends_single_tenant_member_to_its_inbox(client: Client) -> None:
    members.create_tenant(slug="garam", name="가람", admin_email="boss@garam.example.test", by=None)
    user = members.on_first_social_login(_profile("boss@garam.example.test"))
    assert user is not None
    client.force_login(user)
    response = client.get("/")
    assert response.status_code == 302 and response["Location"] == "/t/garam/"
