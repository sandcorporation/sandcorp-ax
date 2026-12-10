"""시험 도우미: 테넌트 하나에 앉은 사람(`Seat`)과 테넌트 둘 격리 대조.

격리 시험의 틀 — 티켓마다 더한 화면·API 주소를 `assert_isolated` 에 넣는다.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from django.contrib.auth.models import User
from django.core.mail.backends.base import BaseEmailBackend
from django.core.mail.message import EmailMessage
from django.test import Client
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Tenant

from accounts import members
from accounts.models import Invite


class BrokenMail(BaseEmailBackend):
    """메일 서버가 응답하지 않는 메일 백엔드(`override_settings(EMAIL_BACKEND=BROKEN_MAIL)`)."""

    def send_messages(self, email_messages: Sequence[EmailMessage]) -> int:
        raise OSError("메일 서버 응답 없음")


BROKEN_MAIL = "accounts.testing.BrokenMail"


@dataclass
class Seat:
    tenant: Tenant
    user: User
    client: Client

    def url(self, rest: str = "") -> str:
        return f"/t/{self.tenant.slug}/{rest}"


def seat(slug: str, *, role: str = Invite.Role.OWNER, email: str | None = None) -> Seat:
    tenant = Tenant.objects.filter(slug=slug).first() or Tenant.objects.create(
        slug=slug, name=f"{slug} 상사"
    )
    address = email or f"{role}@{slug}.example.test"
    user = User.objects.create(username=address, email=address)
    with with_tenant(tenant):
        invite = Invite.objects.create(email=address, role=role)
    members.accept(invite, user)
    client = Client()
    client.force_login(user)
    return Seat(tenant, user, client)


def assert_isolated(other: Seat, paths: Iterable[str], needles: Iterable[str]) -> None:
    """`other` 테넌트의 화면·API(`paths`, 그 테넌트 기준 상대 주소)에 `needles` 가 0건."""
    needles = list(needles)
    for path in paths:
        response = other.client.get(other.url(path))
        assert response.status_code == 200, (path, response.status_code)
        body = response.content.decode()
        leaked = [n for n in needles if n in body]
        assert not leaked, (path, leaked)


def assert_closed(intruder: Seat, owner: Seat, paths: Iterable[str]) -> None:
    """`intruder` 가 `owner` 테넌트 주소를 열면 거부(403)."""
    for path in paths:
        response = intruder.client.get(owner.url(path))
        assert response.status_code == 403, (path, response.status_code)
