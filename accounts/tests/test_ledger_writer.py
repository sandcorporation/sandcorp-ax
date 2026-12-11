"""「거래처 장부 쓰기」: 직원에게만 주고 거둔다. 관리자·소유자는 늘 가진다."""

from __future__ import annotations

import pytest
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import NotFound, NotPermitted
from sandcorp_kit.core.models import Membership
from sandcorp_kit.core.principal import SESSION_ISSUER, Principal
from sandcorp_kit.core.scopes import has_scope
from sandcorp_kit.perm.effective import membership_scopes

from accounts import members
from accounts.testing import Seat, seat

SCOPE = "ledger_customer.write"


def _membership(who: Seat) -> int:
    return Membership.objects.get(tenant=who.tenant, user=who.user).pk


def _principal(who: Seat) -> Principal:
    held = _membership(who)
    return Principal(
        iss=SESSION_ISSUER,
        sub=str(who.user.pk),
        kind="user",
        via="web",
        user_id=str(who.user.pk),
        tenant_id=who.tenant.pk,
        membership_id=held,
        scopes=membership_scopes(held),
    )


def _writes(who: Seat) -> bool:
    return has_scope(membership_scopes(_membership(who)), SCOPE)


def test_staff_gets_and_loses_it_and_stays_staff(db: None) -> None:
    owner, staff = seat("alpha"), seat("alpha", role="staff")
    assert not _writes(staff)
    with with_tenant(owner.tenant):
        members.set_ledger_writer(_principal(owner), _membership(staff), True)
        members.set_ledger_writer(_principal(owner), _membership(staff), True)  # 두 번 눌러도
        assert _writes(staff)
        assert [r.role for r in members.roster() if r.email == staff.user.email] == ["직원"]
        members.set_ledger_writer(_principal(owner), _membership(staff), False)
        assert not _writes(staff)


@pytest.mark.parametrize("role", ["owner", "admin"])
def test_owner_and_admin_cannot_lose_it(db: None, role: str) -> None:
    actor, target = seat("alpha", email="boss@alpha.example.test"), seat("alpha", role=role)
    with with_tenant(actor.tenant):
        for allowed in (False, True):
            with pytest.raises(members.StaffOnly):
                members.set_ledger_writer(_principal(actor), _membership(target), allowed)
    assert _writes(target)


def test_only_member_managers_of_that_tenant_change_it(db: None) -> None:
    staff, other = seat("alpha", role="staff"), seat("bravo")
    colleague = seat("alpha", role="staff", email="two@alpha.example.test")
    with with_tenant(staff.tenant), pytest.raises(NotPermitted):
        members.set_ledger_writer(_principal(staff), _membership(colleague), True)
    with with_tenant(other.tenant), pytest.raises(NotFound):
        members.set_ledger_writer(_principal(other), _membership(colleague), True)
    assert not _writes(colleague)
