"""설정 > 관리 역할: 관리자만, 직원 줄만, 「거래처 장부 쓰기」 주기·거두기."""

from __future__ import annotations

import re

from sandcorp_kit.core.models import Membership
from sandcorp_kit.core.scopes import has_scope
from sandcorp_kit.perm.effective import membership_scopes

from accounts.testing import Seat, seat

PATH = "members/roles/"


def _membership(who: Seat) -> int:
    return Membership.objects.get(tenant=who.tenant, user=who.user).pk


def _writes(who: Seat) -> bool:
    return has_scope(membership_scopes(_membership(who)), "ledger_customer.write")


def _boxes(who: Seat) -> list[tuple[str, bool]]:
    """(체크칸 이름, 켜짐)."""
    page = who.client.get(who.url(PATH)).content.decode()
    found = re.findall(r'type="checkbox"[^>]*aria-label="([^"]*)"( checked)?', page)
    return [(name, bool(on)) for name, on in found]


def test_admin_gives_and_takes_it_from_staff(db: None) -> None:
    owner, staff = seat("alpha"), seat("alpha", role="staff")
    seat("alpha", role="admin")
    name = "staff@alpha.example.test 거래처 장부 쓰기"
    assert _boxes(owner) == [(name, False)]  # 관리자·소유자 줄은 없다

    given = owner.client.post(
        owner.url(PATH), {"membership": _membership(staff), "allowed": "1"}, follow=True
    )
    assert "staff@alpha.example.test · 거래처 장부 쓰기 줌" in given.content.decode()
    assert _writes(staff) and _boxes(owner) == [(name, True)]

    # 체크를 풀면 `allowed` 없이 온다.
    taken = owner.client.post(owner.url(PATH), {"membership": _membership(staff)}, follow=True)
    assert "거래처 장부 쓰기 거둠" in taken.content.decode()
    assert not _writes(staff)


def test_admin_row_cannot_be_changed(db: None) -> None:
    owner, admin = seat("alpha"), seat("alpha", role="admin")
    refused = owner.client.post(owner.url(PATH), {"membership": _membership(admin)})
    assert refused.status_code == 409 and "저장하지 못했습니다" in refused.content.decode()
    assert _writes(admin)
    assert "직원이 없습니다." in refused.content.decode()


def test_only_that_tenants_member_managers(db: None) -> None:
    staff, other = seat("alpha", role="staff"), seat("bravo")
    assert staff.client.get(staff.url(PATH)).status_code == 403
    mine = {"membership": _membership(staff), "allowed": "1"}
    assert staff.client.post(staff.url(PATH), mine).status_code == 403
    assert other.client.post(other.url(PATH), mine).status_code == 404
    assert not _writes(staff)
