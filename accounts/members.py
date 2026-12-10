"""테넌트 만들기·초대 받아들이기·첫 로그인 가입 정책.

- 운영자(`AX_OPERATOR_EMAILS`)는 관리 화면에서 테넌트와 첫 관리자(초대)를 만든다.
- 사람은 sandcorp-auth 로만 들어온다. 확인된 메일로 열린 초대가 있을 때만 계정을 만든다
  (`ON_FIRST_SOCIAL_LOGIN`). 초대를 받아들이면 그 테넌트의 `active` 멤버십과 역할이 생긴다.
"""

from __future__ import annotations

from django.conf import settings
from django.contrib.auth.models import AbstractBaseUser, User
from django.db import transaction
from sandcorp_kit.auth.social import SocialProfile
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import current_tenant, with_tenant
from sandcorp_kit.core.models import Membership, Tenant
from sandcorp_kit.perm.models import Role, RoleAssignment

from accounts import mailing
from accounts.models import Invite


def operator_emails() -> frozenset[str]:
    return frozenset(e.strip().lower() for e in settings.AX_OPERATOR_EMAILS if e.strip())


def is_operator(user: AbstractBaseUser) -> bool:
    """지금 운영자 목록(`AX_OPERATOR_EMAILS`)에 그 로그인 메일이 있나 — 요청마다 본다.

    `is_staff` 는 화면 표시용 그림자일 뿐이다. 목록에서 빼면 다음 요청부터 운영자 화면이 닫힌다.
    """
    email = str(getattr(user, "email", "") or "").strip().lower()
    return bool(email) and email in operator_emails()


def open_invites(email: str) -> list[Invite]:
    if not email:
        return []
    rows = Invite.unscoped(reason="초대 받아들이기: 로그인한 메일의 열린 초대").filter(
        email__iexact=email, accepted_at__isnull=True
    )
    return list(rows.select_related("tenant"))


@transaction.atomic
def accept(invite: Invite, user: User) -> Membership:
    tenant = invite.tenant
    with with_tenant(tenant):
        membership, _ = Membership.objects.update_or_create(
            tenant=tenant, user=user, defaults={"status": Membership.Status.ACTIVE}
        )
        role = Role.objects.get(tenant=None, key=invite.role)
        RoleAssignment.objects.get_or_create(
            membership=membership, role=role, defaults={"granted_by_id": invite.invited_by_id}
        )
        invite.accepted_at = now()
        invite.accepted_by = user
        invite.save(update_fields=["accepted_at", "accepted_by"])
    return membership


def accept_open(user: User, invite_id: int) -> Invite | None:
    """사용자가 누른 초대 하나를 받아들인다 — 그 사람 메일의 열린 초대일 때만."""
    for invite in open_invites(user.email):
        if invite.pk == invite_id:
            accept(invite, user)
            return invite
    return None


def on_first_social_login(profile: SocialProfile) -> User | None:
    """`AUTH["ON_FIRST_SOCIAL_LOGIN"]` — 확인된 메일에 열린 초대가 있거나 운영자일 때만 가입.

    초대는 여기서 받아들이지 않는다. 첫 화면에서 사용자가 「받아들이기」를 눌러야 들어간다.
    """
    email = profile.email.strip().lower()
    if not email or not profile.email_verified:
        return None
    operator = email in operator_emails()
    invites = open_invites(email)
    if not invites and not operator:
        return None
    user, _ = User.objects.get_or_create(
        username=email, defaults={"email": email, "is_staff": operator}
    )
    if operator and not user.is_staff:  # 초대가 먼저 만든 계정
        user.is_staff = True
        user.save(update_fields=["is_staff"])
    return user


def active_tenants(user: AbstractBaseUser) -> list[Tenant]:
    rows = Membership.objects.filter(
        user_id=user.pk, status=Membership.Status.ACTIVE, tenant__status=Tenant.Status.ACTIVE
    ).select_related("tenant")
    return sorted((m.tenant for m in rows), key=lambda t: t.name)


STATUS_LABEL = {"invited": "초대됨", "active": "들어옴", "disabled": "막힘"}
NO_INVITE = "초대 없음"
"""invited 멤버십인데 열린 초대 행이 없다 — 첫 화면에 받을 초대가 없어 「초대됨」이 아니다."""


class AlreadyMember(Exception):
    pass


@transaction.atomic
def invite(email: str, role: str, by: AbstractBaseUser | None) -> Invite:
    """문맥 테넌트에 초대: 계정(로그인 전)과 `invited` 멤버십, 열린 초대 한 줄.

    로그인하면(`accept`) 멤버십이 `active` 가 되고 역할이 붙는다.
    """
    email = email.strip().lower()
    tenant = current_tenant()
    user = User.objects.filter(username=email).first()
    if user is None:
        user = User(username=email, email=email)
        user.set_unusable_password()
        user.save()
    membership = Membership.objects.filter(tenant=tenant, user=user).first()
    if membership is not None and membership.status == Membership.Status.ACTIVE:
        raise AlreadyMember(email)
    if membership is None:
        Membership.objects.create(tenant=tenant, user=user, status=Membership.Status.INVITED)
    found = Invite.objects.filter(email=email, accepted_at__isnull=True).first()
    if found is not None:
        found.role = role
        found.save(update_fields=["role"])
        return found
    return Invite.objects.create(email=email, role=role, invited_by_id=by.pk if by else None)


def send_invite(invite: Invite, home_url: str) -> bool:
    """초대 메일. 실패해도 초대는 남는다 — 구성원·운영자 화면에서 다시 보낸다."""
    tenant = invite.tenant
    return mailing.send(
        f"{tenant.name} AX 초대",
        f"{tenant.name}에서 {invite.get_role_display()}(으)로 초대했습니다.\n"
        f"이 메일 주소로 로그인하세요: {home_url}",
        [invite.email],
        target_type="accounts.invite",
        target_id=invite.pk,
        tenant_id=invite.tenant_id,
    )


def open_invite(email: str) -> Invite | None:
    """문맥 테넌트의 그 메일 열린 초대."""
    return Invite.objects.filter(email=email.strip().lower(), accepted_at__isnull=True).first()


def first_admin_invite(tenant: Tenant) -> Invite | None:
    """그 테넌트의 아직 받아들이지 않은 소유자 초대(운영자 화면에서 다시 보내기)."""
    with with_tenant(tenant):
        return Invite.objects.filter(role=Invite.Role.OWNER, accepted_at__isnull=True).first()


@transaction.atomic
def create_tenant(
    *, slug: str, name: str, admin_email: str, by: AbstractBaseUser | None, home_url: str = ""
) -> Tenant:
    """테넌트와 첫 관리자(소유자) 초대. `home_url` 이 있으면 커밋 뒤 초대 메일."""
    tenant = Tenant.objects.create(slug=slug, name=name)
    with with_tenant(tenant):
        made = invite(admin_email, Invite.Role.OWNER, by)
    if home_url:
        transaction.on_commit(lambda: send_invite(made, home_url), robust=True)
    return tenant


def _state(membership: Membership, waiting: bool) -> str:
    if membership.status == Membership.Status.INVITED and not waiting:
        return NO_INVITE
    return STATUS_LABEL.get(membership.status, membership.status)


def roster() -> list[tuple[str, str, str, bool]]:
    """문맥 테넌트의 (메일, 역할 이름, 상태 이름, 열린 초대 있음) — 초대한 사람과 들어온 사람.

    「초대됨」은 열린 초대 행이 있을 때만이다. 첫 화면(`open_invites`)도 같은 행을 본다.
    """
    tenant = current_tenant()
    rows = Membership.objects.filter(tenant=tenant).select_related("user").order_by("user__email")
    roles = {
        a.membership_id: a.role.name
        for a in RoleAssignment.objects.filter(membership__tenant=tenant).select_related("role")
    }
    waiting = {i.email: i.get_role_display() for i in Invite.objects.filter(accepted_at=None)}
    return [
        (
            m.user.email,
            roles.get(m.pk) or waiting.get(m.user.email, ""),
            _state(m, m.user.email in waiting),
            m.user.email in waiting,
        )
        for m in rows
    ]
