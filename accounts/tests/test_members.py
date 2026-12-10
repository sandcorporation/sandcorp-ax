"""관리자가 메일로 직원을 초대 → 로그인하면 그 테넌트 직원으로만 들어간다. 테넌트 격리."""

from django.core import mail
from django.core.management import call_command
from django.test import Client
from sandcorp_kit.auth.social import SocialProfile
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Membership
from sandcorp_kit.perm.roles import role_keys

from accounts import members
from accounts.models import Invite
from accounts.testing import Seat, assert_closed, assert_isolated

NEW = "newbie@alpha.example.test"


def _profile(email: str) -> SocialProfile:
    return SocialProfile("sandcorp", f"sub-{email}", email, True, issuer="https://idp.example.test")


def test_invite_mail_then_login_joins_only_that_tenant(two_tenants: tuple[Seat, Seat]) -> None:
    a, b = two_tenants
    r = a.client.post(a.url("members/"), {"email": NEW.upper(), "role": "staff"})
    assert r.status_code == 303
    (sent,) = mail.outbox
    assert sent.to == [NEW]
    assert "http://testserver/" in sent.body
    membership = Membership.objects.get(user__email=NEW)
    assert (membership.tenant_id, membership.status) == (a.tenant.pk, "invited")
    assert "초대됨" in a.client.get(a.url("members/")).content.decode()

    user = members.on_first_social_login(_profile(NEW))
    assert user is not None
    client = Client()
    client.force_login(user)
    assert client.get("/").status_code == 200  # 받은 초대 목록
    with with_tenant(a.tenant):
        invite = Invite.objects.get(email=NEW)
    assert client.post(f"/invites/{invite.pk}/accept/").status_code == 303
    membership.refresh_from_db()
    assert membership.status == "active"
    with with_tenant(a.tenant):
        assert role_keys(membership) == ["staff"]
    assert [t.slug for t in members.active_tenants(user)] == ["alpha"]
    assert client.get(a.url()).status_code == 200
    assert client.get(b.url()).status_code == 403
    blocked = client.get(a.url("members/"), HTTP_ACCEPT="text/html")  # 설정은 관리자만(#44)
    assert blocked.status_code == 403 and "권한이 없습니다" in blocked.content.decode()
    invite_again = {"email": "x@example.test", "role": "staff"}
    assert client.post(a.url("members/"), invite_again).status_code == 403  # 직원은 초대 못 함


def test_member_already_in_cannot_be_invited_again(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    r = a.client.post(a.url("members/"), {"email": a.user.email, "role": "staff"})
    assert r.status_code == 400
    assert "이미 들어온 사람입니다." in r.content.decode()
    assert mail.outbox == []


def test_members_are_isolated(two_tenants: tuple[Seat, Seat]) -> None:
    a, b = two_tenants
    a.client.post(a.url("members/"), {"email": NEW, "role": "admin"})
    assert_isolated(b, ["members/"], [NEW, a.user.email])
    assert_closed(b, a, ["members/"])


def test_admin_sees_flow_and_limit_read_only(two_tenants: tuple[Seat, Seat]) -> None:
    a, b = two_tenants

    call_command("set_ai_limit", "alpha", "4", "시험")
    body = a.client.get(a.url("members/")).content.decode()
    assert "<dt>월 AI 한도</dt><dd>4.00 USD</dd>" in body
    assert "<dt>흐름</dt><dd>켜짐</dd>" in body
    assert 'name="enabled"' not in body  # 바꾸기는 운영자 화면에서만
    assert "4.00 USD" not in b.client.get(b.url("members/")).content.decode()
