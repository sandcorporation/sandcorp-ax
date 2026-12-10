"""설정 목록에 「초대됨」인 사람은 그 메일로 로그인하면 첫 화면에서 초대를 받아들일 수 있다(#39).

근본 원인: 목록의 상태는 키트 `Membership.status`(기본값 invited)를, 첫 화면은 `accounts.Invite`
열린 행을 봤다. Invite 행 없는 invited 멤버십은 목록에선 「초대됨」, 첫 화면에선 「초대되지 않음」.
"""

from django.contrib.auth.models import User
from django.test import Client
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Membership

from accounts import members
from accounts.testing import Seat

INVITED = "초대됨"


def _login(email: str) -> Client:
    client = Client()
    client.force_login(User.objects.get(email=email))
    return client


def _listed_invited(owner: Seat) -> list[str]:
    with with_tenant(owner.tenant):
        return [email for email, _, state, _ in members.roster() if state == INVITED]


def test_everyone_listed_as_invited_sees_the_invite(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    a.client.post(a.url("members/"), {"email": "new@alpha.example.test", "role": "staff"})
    orphan = User.objects.create(
        username="orphan@alpha.example.test", email="orphan@alpha.example.test"
    )
    Membership.objects.create(tenant=a.tenant, user=orphan)  # 키트 기본값 invited, Invite 행 없음

    listed = _listed_invited(a)
    assert "new@alpha.example.test" in listed
    for email in listed:
        body = _login(email).get("/").content.decode()
        assert "받아들이기" in body, email
    orphan_row = next(
        r for r in a.client.get(a.url("members/")).context["rows"] if r[0] == orphan.email
    )
    assert orphan_row[2] == "초대 없음"


def test_orphan_reinvite_then_login_joins(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    orphan = User.objects.create(
        username="orphan@alpha.example.test", email="orphan@alpha.example.test"
    )
    Membership.objects.create(tenant=a.tenant, user=orphan)
    assert (
        a.client.post(a.url("members/"), {"email": orphan.email, "role": "staff"}).status_code
        == 303
    )
    assert _listed_invited(a) == [orphan.email]

    client = _login(orphan.email)
    (invite,) = members.open_invites(orphan.email)
    assert client.post(f"/invites/{invite.pk}/accept/").status_code == 303
    assert client.get("/")["Location"] == a.url()  # 한 회사뿐이면 그 확인함으로
