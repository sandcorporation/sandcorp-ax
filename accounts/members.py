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
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Membership, Tenant
from sandcorp_kit.perm.models import Role, RoleAssignment

from accounts.models import Invite


def operator_emails() -> frozenset[str]:
    return frozenset(e.strip().lower() for e in settings.AX_OPERATOR_EMAILS if e.strip())


def is_operator(user: AbstractBaseUser) -> bool:
    return bool(getattr(user, "is_staff", False))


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


def accept_pending(user: User) -> int:
    invites = open_invites(user.email)
    for invite in invites:
        accept(invite, user)
    return len(invites)


def on_first_social_login(profile: SocialProfile) -> User | None:
    """`AUTH["ON_FIRST_SOCIAL_LOGIN"]` — 확인된 메일에 열린 초대가 있거나 운영자일 때만 가입."""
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
    for invite in invites:
        accept(invite, user)
    return user


def active_tenants(user: AbstractBaseUser) -> list[Tenant]:
    rows = Membership.objects.filter(
        user_id=user.pk, status=Membership.Status.ACTIVE, tenant__status=Tenant.Status.ACTIVE
    ).select_related("tenant")
    return sorted((m.tenant for m in rows), key=lambda t: t.name)


@transaction.atomic
def create_tenant(*, slug: str, name: str, admin_email: str, by: AbstractBaseUser | None) -> Tenant:
    tenant = Tenant.objects.create(slug=slug, name=name)
    with with_tenant(tenant):
        Invite.objects.create(
            email=admin_email.strip().lower(),
            role=Invite.Role.OWNER,
            invited_by_id=by.pk if by is not None else None,
        )
    return tenant
