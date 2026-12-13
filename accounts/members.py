"""테넌트 만들기·초대 받아들이기·첫 로그인 가입 정책.

- 운영자(`AX_OPERATOR_EMAILS`)는 관리 화면에서 테넌트와 첫 관리자(초대)를 만든다.
- 사람은 sandcorp-auth 로만 들어온다. 확인된 메일로 열린 초대가 있을 때만 계정을 만든다
  (`ON_FIRST_SOCIAL_LOGIN`). 초대를 받아들이면 그 테넌트의 `active` 멤버십과 역할이 생긴다.
- 로그인 제공자가 준 이름은 로그인마다 계정에 담는다(`ALLOW_SOCIAL_LOGIN`).
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass

from django.conf import settings
from django.contrib.auth.models import AbstractBaseUser, User
from django.db import transaction
from django.db.models import QuerySet
from sandcorp_kit.audit.record import record_change
from sandcorp_kit.auth.models import ExternalIdentity
from sandcorp_kit.auth.social import SocialProfile
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import current_tenant, with_tenant
from sandcorp_kit.core.errors import Conflict, NotFound
from sandcorp_kit.core.models import Membership, Tenant
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.perm.check import require
from sandcorp_kit.perm.models import Role, RoleAssignment
from sandcorp_kit.perm.roles import (
    assign_role,
    disable_membership,
    enable_membership,
    find_membership,
    role_keys,
    unassign_role,
)

from accounts import mailing
from accounts.models import Invite, expiry_cutoff

LEDGER_WRITER = "ledger_writer"  # 직원에게 덧붙이는 「거래처 장부 쓰기」 역할
NAME_MAX = 150  # `User.first_name` 열 길이


def operator_emails() -> frozenset[str]:
    return frozenset(e.strip().lower() for e in settings.AX_OPERATOR_EMAILS if e.strip())


def is_operator(user: AbstractBaseUser) -> bool:
    """지금 운영자 목록(`AX_OPERATOR_EMAILS`)에 그 로그인 메일이 있나 — 요청마다 본다.

    `is_staff` 는 화면 표시용 그림자일 뿐이다. 목록에서 빼면 다음 요청부터 운영자 화면이 닫힌다.
    """
    email = str(getattr(user, "email", "") or "").strip().lower()
    return bool(email) and email in operator_emails()


def _pending(rows: QuerySet[Invite]) -> QuerySet[Invite]:
    """받아들이지도 취소하지도 않은 초대(만료 포함) — 테넌트·메일마다 하나."""
    return rows.filter(accepted_at__isnull=True, canceled_at__isnull=True)


def open_invites(email: str) -> list[Invite]:
    """그 메일로 받아들일 수 있는 초대 — 취소·만료된 것은 빠진다."""
    if not email:
        return []
    rows = Invite.unscoped(reason="초대 받아들이기: 로그인한 메일의 열린 초대")
    rows = _pending(rows).filter(email__iexact=email, created_at__gt=expiry_cutoff())
    blocked = Membership.objects.filter(
        user__email__iexact=email, status=Membership.Status.DISABLED
    ).values("tenant_id")
    return list(rows.exclude(tenant_id__in=blocked).select_related("tenant"))


class Blocked(Exception):
    """막힌(disabled) 사람은 걸린 초대로도 들어오지 못한다 — 되살리기는 관리자 몫이다.
    그새 거둔(취소·삭제) 초대도 같다."""


@transaction.atomic
def accept(invite: Invite, user: User) -> Membership:
    tenant = invite.tenant
    with with_tenant(tenant):
        # 목록을 읽은 뒤 운영자가 주소를 바꾸거나 테넌트를 지웠으면 잠금에서 기다렸다가 거른다.
        if _pending(Invite.objects.select_for_update().filter(pk=invite.pk)).first() is None:
            raise Blocked(invite.pk)
        membership, _ = Membership.objects.select_for_update().get_or_create(
            tenant=tenant, user=user, defaults={"status": Membership.Status.ACTIVE}
        )
        if membership.status == Membership.Status.DISABLED:
            raise Blocked(membership.pk)
        if membership.status != Membership.Status.ACTIVE:
            membership.status = Membership.Status.ACTIVE
            membership.save(update_fields=["status"])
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
            try:
                accept(invite, user)
            except Blocked:  # 목록을 읽은 뒤 막혔다
                return None
            return invite
    return None


def _storable(text: str) -> str:
    """줄바꿈은 빈칸으로, 제어 글자(NUL 포함)·짝 없는 서러게이트(DB 가 못 받는다)는 뺀다."""
    spaced = " ".join(text.splitlines())
    return "".join(c for c in spaced if unicodedata.category(c) not in ("Cc", "Cs"))


def _fill_name(users: QuerySet[User], display_name: str) -> None:
    """로그인 제공자가 준 이름을 `first_name` 한 칸에 — `get_full_name()` 이 받은 글 그대로(#408).

    비어 오면 있던 이름을 두고, 길면 열 길이에서 자른다. 꺼진 계정은 바꾸지 않는다.
    `update` 라 저장 신호·감사 기록이 없다.
    """
    name = _storable(display_name).strip()[:NAME_MAX].strip()
    if name:
        rows = users.filter(is_active=True).exclude(first_name=name, last_name="")
        rows.update(first_name=name, last_name="")


def allow_social_login(profile: SocialProfile) -> bool:
    """`AUTH["ALLOW_SOCIAL_LOGIN"]` — 아무도 거르지 않는다.

    키트가 로그인마다 `SocialProfile` 을 앱에 주는 자리라, 이미 이어진 계정의 이름을 여기서 따라
    바꾼다(아직 안 이어진 계정은 `on_first_social_login`). 키트가 거부할 연결(다른 발급자·꺼진
    계정)은 바꾸지 않는다.
    """
    linked = ExternalIdentity.objects.filter(
        provider=profile.provider, provider_sub=profile.sub, issuer=profile.issuer
    )
    users = User.objects.filter(pk__in=linked.values("user_id"))
    _fill_name(users, profile.display_name)
    return True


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
    _fill_name(User.objects.filter(pk=user.pk), profile.display_name)
    return user


def active_tenants(user: AbstractBaseUser) -> list[Tenant]:
    rows = Membership.objects.filter(
        user_id=user.pk, status=Membership.Status.ACTIVE, tenant__status=Tenant.Status.ACTIVE
    ).select_related("tenant")
    return sorted((m.tenant for m in rows), key=lambda t: t.name)


STATUS_LABEL = {"invited": "초대됨", "active": "사용 중", "disabled": "막힘"}
# 소유자 역할 — 「소유자는 막을 수 없다」 알림과 보호된 줄(구성원 목록)이 같은 조건을 쓴다(#111-21)
OWNER_ROLE = {"role__tenant": None, "role__key": Invite.Role.OWNER}
NO_INVITE = "초대 없음"
"""invited 멤버십인데 열린 초대 행이 없다 — 첫 화면에 받을 초대가 없어 「초대됨」이 아니다."""
EXPIRED = "초대 만료"
CANCELED = "초대 취소됨"


class AlreadyMember(Exception):
    """이미 들어왔거나(active) 막힌(disabled) 사람 — `args[1]` 이 멤버십 상태."""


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
    if membership is not None and membership.status != Membership.Status.INVITED:
        raise AlreadyMember(email, membership.status)
    if membership is None:
        Membership.objects.create(tenant=tenant, user=user, status=Membership.Status.INVITED)
    found = _pending(Invite.objects.filter(email=email)).first()
    if found is not None:  # 다시 초대하면 역할을 바꾸고 기한을 새로 잰다
        found.role = role
        found.created_at = now()
        found.save(update_fields=["role", "created_at"])
        return found
    return Invite.objects.create(email=email, role=role, invited_by_id=by.pk if by else None)


def send_invite(invite: Invite, home_url: str) -> bool:
    """초대 메일. 실패해도 초대는 남는다 — 구성원·운영자 화면에서 다시 보낸다."""
    tenant = invite.tenant
    return mailing.send(
        f"{tenant.name} AX 초대",
        f"{tenant.name}에서 {invite.get_role_display()}(으)로 초대했습니다.\n"
        "AX 는 들어온 문의·주문을 AI 가 정리하고 사람이 확인해 처리하는 업무 화면입니다.\n"
        f"이 메일 주소({invite.email})로 로그인하면 초대가 받아들여집니다: {home_url}\n"
        f"초대는 보낸 날부터 {settings.AX_INVITE_DAYS}일 안에만 쓸 수 있습니다. "
        "기한이 지났으면 관리자에게 다시 보내 달라고 하세요.",
        [invite.email],
        target_type="accounts.invite",
        target_id=invite.pk,
        tenant_id=invite.tenant_id,
    )


def open_invite(email: str) -> Invite | None:
    """문맥 테넌트의 그 메일 걸린 초대(만료 포함 — 다시 보내면 기한을 새로 잰다)."""
    return _pending(Invite.objects.filter(email=email.strip().lower())).first()


def renew(invite: Invite) -> None:
    """다시 보내기 — 만료 기한을 지금부터 새로 잰다."""
    with with_tenant(invite.tenant):  # 운영자 화면은 테넌트 문맥 밖에서 부른다
        invite.created_at = now()
        invite.save(update_fields=["created_at"])


def cancel_invite(email: str, by: AbstractBaseUser | None) -> Invite | None:
    """문맥 테넌트의 걸린 초대를 취소한다. 소유자 초대는 운영자 몫이라 없는 것과 같다."""
    found = open_invite(email)
    if found is None or found.role == Invite.Role.OWNER:
        return None
    withdraw(found, by)
    return found


def withdraw(found: Invite, by: AbstractBaseUser | None) -> None:
    """걸린 초대를 거둔다(문맥 테넌트) — 그 초대로는 들어올 수 없다."""
    found.canceled_at = now()
    found.save(update_fields=["canceled_at"])
    record_change(
        "accounts.invite.canceled",
        target_type="accounts.invite",
        target_id=found.pk,
        changes={"canceled_at": [None, found.canceled_at.isoformat()]},
        meta={"by": by.pk if by else None},
    )


def block(principal: Principal, membership_id: int) -> Membership:
    """구성원 막기 — 키트 `disable_membership`(자기 자신·마지막 owner 거부, 다른 테넌트는 404).

    막힌 멤버십은 다음 요청부터 키트 문지기(`TenantForbidden`)가 테넌트 화면을 닫는다.
    """
    _not_invited(membership_id)
    return disable_membership(principal, membership_id)


@transaction.atomic
def restore(principal: Principal, membership_id: int) -> Membership:
    """막힌 구성원을 되살린다 — 키트 `enable_membership`(막기와 같은 입구, 다른 테넌트는 404)."""
    _not_invited(membership_id)
    return enable_membership(principal, membership_id)


def refusal(principal: Principal, membership_id: int, action: str) -> str:
    """역할 보호 규칙(`RoleProtected`)에 걸린 막기·되살리기를 화면 알림 글로."""
    target = find_membership(membership_id)
    if target.pk == principal.membership_id:
        return "자기 자신은 막을 수 없습니다."
    if RoleAssignment.objects.filter(membership=target, **OWNER_ROLE).exists():
        return "소유자는 막을 수 없습니다." if action == "block" else "소유자는 되살릴 수 없습니다."
    return "이 구성원은 막거나 되살릴 수 없습니다."


@dataclass(frozen=True)
class LedgerStaff:
    """관리 역할 화면 한 줄."""

    membership_id: int
    email: str
    writes_ledger: bool


def ledger_staff() -> list[LedgerStaff]:
    """문맥 테넌트의 들어와 있는 직원과 「거래처 장부 쓰기」 여부. 관리자·소유자는 늘 가지므로
    없다."""
    tenant = current_tenant()
    keys: dict[int, set[str]] = {}
    assigned = RoleAssignment.objects.filter(membership__tenant=tenant)
    for membership_id, key in assigned.values_list("membership_id", "role__key"):
        keys.setdefault(membership_id, set()).add(key)
    active = Membership.objects.filter(tenant=tenant, status=Membership.Status.ACTIVE)
    return [
        LedgerStaff(m.pk, m.user.email, LEDGER_WRITER in held)
        for m in active.select_related("user").order_by("user__email")
        if Invite.Role.STAFF in (held := keys.get(m.pk, set()))
        and not held & {Invite.Role.OWNER, Invite.Role.ADMIN}
    ]


class StaffOnly(Conflict):
    """「거래처 장부 쓰기」는 직원에게만 주고 거둔다 — 관리자·소유자는 늘 가진다."""

    code = "ledger_writer_staff_only"


@transaction.atomic
def set_ledger_writer(principal: Principal, membership_id: int, allowed: bool) -> None:
    """직원에게 「거래처 장부 쓰기」를 주거나 거둔다(`member.manage`, 다른 테넌트는 404)."""
    require(principal, "member.manage")
    held = set(role_keys(find_membership(membership_id)))
    if Invite.Role.STAFF not in held or held & {Invite.Role.OWNER, Invite.Role.ADMIN}:
        raise StaffOnly("관리자·소유자는 늘 가집니다. 직원에게만 주고 거둡니다.")
    change = assign_role if allowed else unassign_role
    change(principal, membership_id, LEDGER_WRITER)


def _not_invited(membership_id: int) -> None:
    """초대 중인 멤버십은 막기·되살리기 대상이 아니다(초대 취소 길로) — 없는 것과 같다(404).

    초대 중에 막으면 초대가 열린 채 남고, 되살리면 받아들이지 않고 `active` 가 된다.
    """
    if find_membership(membership_id).status == Membership.Status.INVITED:
        raise NotFound("초대 중인 멤버십")


def first_admin_invite(tenant: Tenant) -> Invite | None:
    """그 테넌트의 걸린 소유자 초대(운영자 화면에서 다시 보내기, 만료 포함)."""
    with with_tenant(tenant):
        return _pending(Invite.objects.filter(role=Invite.Role.OWNER)).first()


@transaction.atomic
def create_tenant(*, slug: str, name: str, admin_email: str, by: AbstractBaseUser | None) -> Tenant:
    """테넌트와 첫 관리자(소유자) 초대. 초대 메일은 부른 쪽이 커밋 뒤 `send_invite` 로."""
    tenant = Tenant.objects.create(slug=slug, name=name)
    with with_tenant(tenant):
        invite(admin_email, Invite.Role.OWNER, by)
    return tenant


@dataclass(frozen=True)
class Row:
    """구성원 화면 한 줄. 동작 칸은 그 줄에 보일 단추."""

    email: str
    role: str
    state: str
    membership_id: int
    resend: bool = False
    cancel: bool = False
    block: bool = False
    restore: bool = False


def _row(
    m: Membership, role: str, invite: Invite | None, canceled: bool, me: int | None, guarded: bool
) -> Row:
    """`guarded` 는 보는 사람이 건드릴 수 없는 소유자 줄 — 막기·되살리기 단추가 없다."""
    email = m.user.email
    if m.status == Membership.Status.ACTIVE:
        return Row(email, role, STATUS_LABEL["active"], m.pk, block=m.user_id != me and not guarded)
    if m.status == Membership.Status.DISABLED:
        return Row(email, role, STATUS_LABEL["disabled"], m.pk, restore=not guarded)
    if invite is None:
        return Row(email, role, CANCELED if canceled else NO_INVITE, m.pk)
    state = EXPIRED if invite.expired else STATUS_LABEL["invited"]
    role = role or invite.get_role_display()
    return Row(email, role, state, m.pk, resend=True, cancel=invite.role != Invite.Role.OWNER)


def roster(me: int | None = None) -> list[Row]:
    """문맥 테넌트의 초대한 사람과 들어온 사람. `me` 는 보는 사람(자기 줄엔 막기 단추가 없다).

    「초대됨」은 걸린 초대 행이 있고 기한 안일 때만이다. 첫 화면(`open_invites`)도 같은 행을 본다.
    """
    tenant = current_tenant()
    rows = Membership.objects.filter(tenant=tenant).select_related("user").order_by("user__email")
    # 덧붙인 「거래처 장부 쓰기」는 구성원의 역할 이름이 아니다.
    assigned = (
        RoleAssignment.objects.filter(membership__tenant=tenant)
        .exclude(role__key=LEDGER_WRITER)
        .select_related("role")
    )
    roles = {a.membership_id: a.role.name for a in assigned}
    owners = set(
        RoleAssignment.objects.filter(membership__tenant=tenant, **OWNER_ROLE).values_list(
            "membership_id", flat=True
        )
    )
    viewer_owner = any(m.user_id == me and m.pk in owners for m in rows)
    pending = {i.email: i for i in _pending(Invite.objects.all())}
    canceled = set(Invite.objects.filter(canceled_at__isnull=False).values_list("email", flat=True))
    out = [
        _row(
            m,
            roles.get(m.pk, ""),
            pending.get(m.user.email),
            m.user.email in canceled,
            me,
            m.pk in owners and not viewer_owner,
        )
        for m in rows
    ]
    # 취소된 초대·초대 없는 줄은 쌓이므로 맨 아래로(#111-10) — 나머지 순서는 그대로
    return sorted(out, key=lambda r: r.state in (CANCELED, NO_INVITE))
