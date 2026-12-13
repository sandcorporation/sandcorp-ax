"""로그인 제공자가 준 이름을 계정에 채운다(#408).

근본 원인: 로그인 범위가 `openid email` 이라 이름을 요청하지 않았고, 계정을 만들 때 키트가 넘기는
`SocialProfile.display_name` 도 저장하지 않았다.

키트의 시작 → 콜백 → 가입·로그인 길을 그대로 지난다(발급자만 가짜).
"""

from __future__ import annotations

import urllib.parse
from collections.abc import Iterator

import pytest
from django.contrib.auth.models import User
from django.test import Client
from sandcorp_kit.auth.models import ExternalIdentity
from sandcorp_kit.auth.outbound import use_network
from sandcorp_kit.auth.testing import FakeOidcIssuer
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Tenant

from accounts import members

_IDP = FakeOidcIssuer(
    "https://idp.example.test",
    "test-client",
    "test-only-client-secret",
    id_token_alg="EdDSA",
)
START = "/kit/auth/social/sandcorp/start/?next=/"


@pytest.fixture
def idp() -> Iterator[FakeOidcIssuer]:
    with use_network(_IDP.network):
        yield _IDP


def _invited() -> str:
    """초대한 사람: 계정은 있고 외부 신원은 아직 없다."""
    with with_tenant(Tenant.objects.create(slug="alpha", name="alpha 상사")):
        members.invite("staff@alpha.example.test", "staff", None)
    return "staff@alpha.example.test"


def _log_in(idp: FakeOidcIssuer, email: str, name: str) -> int:
    """새 브라우저로 로그인한다. 콜백의 상태 코드."""
    client = Client()
    authorize = client.get(START)["Location"]
    idp.tamper["id_token"] = {"email_verified": True}
    query = idp.authorize(authorize, sub=f"sub-{email}", email=email, name=name)
    return client.get("/kit/auth/social/sandcorp/callback/", query).status_code


def test_login_asks_for_the_profile_scope(idp: FakeOidcIssuer, db: None) -> None:
    query = urllib.parse.urlsplit(Client().get(START)["Location"]).query
    scope = dict(urllib.parse.parse_qsl(query))["scope"]
    assert scope.split() == ["openid", "email", "profile"]


def test_first_login_saves_the_name_as_received(idp: FakeOidcIssuer, db: None) -> None:
    email = _invited()
    assert _log_in(idp, email, "새 직원") == 302
    assert User.objects.get(email=email).get_full_name() == "새 직원"


def test_next_login_follows_the_name_and_keeps_it_when_none_comes(
    idp: FakeOidcIssuer, db: None
) -> None:
    email = _invited()
    assert _log_in(idp, email, "") == 302  # 이름 없이 먼저 이어진 계정
    assert User.objects.get(email=email).get_full_name() == ""

    assert _log_in(idp, email, "김직원") == 302
    assert User.objects.get(email=email).get_full_name() == "김직원"

    assert _log_in(idp, email, "김 새 이름") == 302
    assert User.objects.get(email=email).get_full_name() == "김 새 이름"

    assert _log_in(idp, email, "  ") == 302  # 빈 이름은 있던 이름을 지우지 않는다
    assert User.objects.get(email=email).get_full_name() == "김 새 이름"


def test_long_name_is_cut_to_the_column(idp: FakeOidcIssuer, db: None) -> None:
    email = _invited()
    assert _log_in(idp, email, "가" * 200) == 302  # 첫 로그인
    assert User.objects.get(email=email).get_full_name() == "가" * 150

    assert _log_in(idp, email, "나" * 301) == 302  # 이어진 계정
    assert User.objects.get(email=email).get_full_name() == "나" * 150


def test_refused_login_does_not_rename_the_account(idp: FakeOidcIssuer, db: None) -> None:
    """발급자가 바뀐 연결은 키트가 거부한다 — 같은 `sub` 라도 다른 사람일 수 있다."""
    email = _invited()
    assert _log_in(idp, email, "김직원") == 302
    ExternalIdentity.objects.update(issuer="https://old-idp.example.test")

    assert _log_in(idp, email, "다른 사람") != 302
    assert User.objects.get(email=email).get_full_name() == "김직원"


def test_disabled_account_keeps_its_name(idp: FakeOidcIssuer, db: None) -> None:
    email = _invited()
    account = User.objects.filter(email=email)
    account.update(first_name="옛 이름", is_active=False)
    assert _log_in(idp, email, "새 이름") != 302  # 첫 연결
    assert account.get().get_full_name() == "옛 이름"

    account.update(is_active=True)
    assert _log_in(idp, email, "옛 이름") == 302
    account.update(is_active=False)
    assert _log_in(idp, email, "새 이름") != 302  # 이어진 계정
    assert account.get().get_full_name() == "옛 이름"


def test_unstorable_characters_are_dropped_and_do_not_block_login(
    idp: FakeOidcIssuer, db: None
) -> None:
    email = _invited()
    assert _log_in(idp, email, "김직원") == 302  # 이어진 계정

    assert _log_in(idp, email, "새\x00 이\x07름\r\n둘\ud800") == 302
    assert User.objects.get(email=email).get_full_name() == "새 이름 둘"

    assert _log_in(idp, email, "\x00\ud800") == 302  # 남는 글이 없으면 이름이 안 온 것
    assert User.objects.get(email=email).get_full_name() == "새 이름 둘"
