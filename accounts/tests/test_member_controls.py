"""초대 취소·만료, 구성원 막기·되살리기(#63). 관리자만, 다른 테넌트는 없는 것과 같다."""

from datetime import UTC, datetime, timedelta

from django.conf import settings
from django.core import mail
from django.test import Client
from sandcorp_kit.auth.social import SocialProfile
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Membership

from accounts import members
from accounts.models import Invite
from accounts.testing import Seat, seat

NEW = "newbie@alpha.example.test"
T0 = datetime(2026, 12, 1, 9, tzinfo=UTC)


def _profile(email: str) -> SocialProfile:
    return SocialProfile("sandcorp", f"sub-{email}", email, True, issuer="https://idp.example.test")


def _state(owner: Seat, email: str) -> str:
    with with_tenant(owner.tenant):
        return next(r.state for r in members.roster() if r.email == email)


def _invite(owner: Seat) -> Invite:
    assert (
        owner.client.post(owner.url("members/"), {"email": NEW, "role": "staff"}).status_code == 303
    )
    with with_tenant(owner.tenant):
        return Invite.objects.get(email=NEW, canceled_at=None)


def _login_new() -> Client:
    user = members.on_first_social_login(_profile(NEW))
    assert user is not None
    client = Client()
    client.force_login(user)
    return client


def test_canceled_invite_cannot_be_accepted(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    invite = _invite(a)
    client = _login_new()  # 초대가 걸려 있을 때 계정이 생겼다

    r = a.client.post(a.url("members/"), {"action": "cancel", "email": NEW})
    assert r.status_code == 303
    assert "초대를 취소했습니다" in a.client.get(a.url("members/")).content.decode()
    assert _state(a, NEW) == "초대 취소됨"
    assert members.open_invites(NEW) == []
    assert client.post(f"/invites/{invite.pk}/accept/").status_code == 404
    assert client.get(a.url()).status_code == 403

    assert _invite(a).pk != invite.pk  # 다시 초대하면 새 초대
    assert _state(a, NEW) == "초대됨"


def test_expired_invite_cannot_be_accepted_until_resent(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    with use_clock(FixedClock(T0)):
        invite = _invite(a)
        client = _login_new()
    with use_clock(FixedClock(T0 + timedelta(days=7, seconds=1))):
        assert _state(a, NEW) == "초대 만료"
        assert members.open_invites(NEW) == []
        assert client.post(f"/invites/{invite.pk}/accept/").status_code == 404

        r = a.client.post(a.url("members/"), {"action": "resend", "email": NEW})
        assert r.status_code == 303
        assert _state(a, NEW) == "초대됨"
        assert client.post(f"/invites/{invite.pk}/accept/").status_code == 303
    assert Membership.objects.get(user__email=NEW).status == "active"


def test_blocked_member_is_out_from_next_request_until_restored(
    two_tenants: tuple[Seat, Seat],
) -> None:
    a, _ = two_tenants
    staff = seat("alpha", role=Invite.Role.STAFF)
    membership = Membership.objects.get(tenant=a.tenant, user=staff.user)
    assert staff.client.get(a.url()).status_code == 200

    r = a.client.post(a.url("members/"), {"action": "block", "membership": membership.pk})
    assert r.status_code == 303
    assert _state(a, staff.user.email) == "막힘"
    assert staff.client.get(a.url()).status_code == 403
    again = a.client.post(a.url("members/"), {"email": staff.user.email, "role": "staff"})
    assert again.status_code == 400 and "막힌 사람입니다." in again.content.decode()

    r = a.client.post(a.url("members/"), {"action": "restore", "membership": membership.pk})
    assert r.status_code == 303
    assert _state(a, staff.user.email) == "사용 중"
    assert staff.client.get(a.url()).status_code == 200


def _refused(seat_: Seat, url: str, data: dict[str, object], notice: str) -> None:
    """보호 규칙에 걸린 막기·되살리기는 같은 화면 알림으로 — 오류 JSON 원문이 아니다."""
    r = seat_.client.post(url, data)
    assert r.status_code == 303 and r["Location"] == url
    page = seat_.client.get(url)
    assert page["Content-Type"].startswith("text/html")
    body = page.content.decode()
    assert notice in body and "role_protected" not in body
    assert 'role="alert" tabindex="-1" data-focus><span>' + notice in body  # 거절은 alert 로 읽힌다


def test_self_and_owner_cannot_be_blocked(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    admin = seat("alpha", role=Invite.Role.ADMIN)
    own = Membership.objects.get(tenant=a.tenant, user=a.user)
    mine = Membership.objects.get(tenant=a.tenant, user=admin.user)
    url = a.url("members/")

    _refused(a, url, {"action": "block", "membership": own.pk}, "자기 자신은 막을 수 없습니다.")
    _refused(admin, url, {"action": "block", "membership": own.pk}, "소유자는 막을 수 없습니다.")
    _refused(
        admin, url, {"action": "block", "membership": mine.pk}, "자기 자신은 막을 수 없습니다."
    )
    assert set(Membership.objects.filter(tenant=a.tenant).values_list("status", flat=True)) == {
        "active"
    }
    with with_tenant(a.tenant):
        rows = {r.email: r for r in members.roster(a.user.pk)}
    assert not rows[a.user.email].block and rows[admin.user.email].block


def test_admin_sees_no_block_or_restore_on_owner_row(two_tenants: tuple[Seat, Seat]) -> None:
    """관리자 화면의 소유자 줄엔 막기·되살리기 단추가 없다. 소유자 화면엔 있다(#110)."""
    a, _ = two_tenants
    admin = seat("alpha", role=Invite.Role.ADMIN)
    other = seat("alpha", role=Invite.Role.OWNER, email="second@alpha.example.test")
    url = a.url("members/")
    page = admin.client.get(url).content.decode()
    assert f'aria-label="{a.user.email} 막기"' not in page
    assert f'aria-label="{other.user.email} 막기"' not in page
    assert f'aria-label="{other.user.email} 막기"' in a.client.get(url).content.decode()

    theirs = Membership.objects.get(tenant=a.tenant, user=other.user)
    assert a.client.post(url, {"action": "block", "membership": theirs.pk}).status_code == 303
    page = admin.client.get(url).content.decode()
    assert f'aria-label="{other.user.email} 되살리기"' not in page
    _refused(
        admin, url, {"action": "restore", "membership": theirs.pk}, "소유자는 되살릴 수 없습니다."
    )
    assert f'aria-label="{other.user.email} 되살리기"' in a.client.get(url).content.decode()


def test_staff_and_other_tenant_admin_cannot_cancel_or_block(
    two_tenants: tuple[Seat, Seat],
) -> None:
    a, b = two_tenants
    _invite(a)
    staff = seat("alpha", role=Invite.Role.STAFF)
    target = Membership.objects.get(tenant=a.tenant, user=a.user).pk
    cancel = {"action": "cancel", "email": NEW}
    block = {"action": "block", "membership": target}
    restore = {"action": "restore", "membership": target}

    for data in (cancel, block, restore):
        assert staff.client.post(a.url("members/"), data).status_code == 403
        assert b.client.post(a.url("members/"), data).status_code == 403
        assert b.client.post(b.url("members/"), data).status_code == 404
    assert _state(a, NEW) == "초대됨"
    assert set(Membership.objects.filter(tenant=a.tenant).values_list("status", flat=True)) == {
        "active",
        "invited",
    }


def _invited_membership(a: Seat) -> tuple[Invite, Client, Membership]:
    invite = _invite(a)
    client = _login_new()
    return invite, client, Membership.objects.get(tenant=a.tenant, user__email=NEW)


def test_invited_member_cannot_be_blocked_and_blocked_cannot_accept(
    two_tenants: tuple[Seat, Seat],
) -> None:
    """초대 중인 사람은 막기·되살리기 대상이 아니다(초대 취소 길). 막힌 사람은 초대로 못 든다."""
    a, _ = two_tenants
    invite, client, membership = _invited_membership(a)
    for action in ("block", "restore"):
        r = a.client.post(a.url("members/"), {"action": action, "membership": membership.pk})
        assert r.status_code == 404
    membership.refresh_from_db()
    assert membership.status == "invited"

    membership.status = Membership.Status.DISABLED  # 고치기 전에 막혀 버린 초대 중 멤버십
    membership.save(update_fields=["status"])
    assert members.open_invites(NEW) == []
    assert client.post(f"/invites/{invite.pk}/accept/").status_code == 404
    membership.refresh_from_db()
    assert membership.status == "disabled"
    assert client.get(a.url()).status_code == 403


def test_canceled_invites_sink_below_and_the_invite_mail_says_what_and_until_when(
    two_tenants: tuple[Seat, Seat],
) -> None:
    """취소된 초대는 맨 아래로(#111-10). 초대 메일은 무엇을 하는 곳인지·기한을 적는다(#98-8)."""
    a, _ = two_tenants
    with with_tenant(a.tenant):
        members.invite("aaa@alpha.example.test", Invite.Role.STAFF, a.user)
        members.cancel_invite("aaa@alpha.example.test", a.user)
        made = members.invite("zzz@alpha.example.test", Invite.Role.STAFF, a.user)
        states = [r.state for r in members.roster(a.user.pk)]
        mail.outbox.clear()
        members.send_invite(made, "https://ax.example.test/")
    assert states[-1] == members.CANCELED and members.CANCELED not in states[:-1]
    body = mail.outbox[0].body
    assert f"{settings.AX_INVITE_DAYS}일" in body and "zzz@alpha.example.test" in body
    assert "업무 화면" in body
