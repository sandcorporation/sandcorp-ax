"""로그인한 사람은 어느 화면에서든 로그아웃할 수 있고, 로그아웃하면 브라우저에 남은 화면으로도
아무것도 못 한다(#412).

근본 원인: 키트에 `POST /kit/auth/logout/` 은 있었지만 화면이 그것을 부르는 곳이 없었다.
"""

from __future__ import annotations

import re
from collections.abc import Iterator

import pytest
from django.contrib.auth.models import User
from django.template import loader
from django.test import Client, override_settings
from sandcorp_kit.auth.outbound import use_network
from sandcorp_kit.auth.testing import FakeOidcIssuer
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Tenant

from accounts import members
from accounts.models import Invite
from accounts.testing import Seat, seat
from intake.models import Message
from orders.tests.test_customers import PHONED, _card, _confirm, _fresh, _load, _paste, _step

PAGE = {"Accept": "text/html,application/xhtml+xml"}
FORM = re.compile(r'<form [^>]*action="/logout/"[^>]*>.*?</form>', re.S)
TOKEN = re.compile(r'name="csrfmiddlewaretoken" value="([^"]+)"')
AUTH_HOME = 'href="https://idp.example.test/"'
LOGIN_NEEDED = 'data-blocked="unauthenticated"'
NOT_SAVED = "저장하지 않았습니다"
COOKIE = "ax_login_mark"
MARK = re.compile(r'<script data-mark="([^"]+)"')


def _forms(body: str) -> list[str]:
    return FORM.findall(body)


def _page(client: Client, path: str) -> str:
    return client.get(path, headers=PAGE).content.decode()


def _operator() -> Client:
    user = User.objects.create(username="ops@example.test", email="ops@example.test", is_staff=True)
    client = Client()
    client.force_login(user)
    return client


# ── 틀마다 로그아웃 폼 ───────────────────────────────────────────────────────────────


def test_company_screen_has_logout_in_account_popup_and_menu(db: None) -> None:
    body = _page(seat("alpha").client, "/t/alpha/")
    popup = body[body.index("ax-pop-panel--acct") : body.index("</aside>")]
    menu = body[body.index('id="ax-menu"') : body.index("</dialog>")]
    assert len(_forms(popup)) == 1 and len(_forms(menu)) == 1
    assert all("로그아웃" in f and "csrfmiddlewaretoken" in f for f in _forms(body))


def test_operator_first_and_state_screens_have_logout(db: None) -> None:
    who = seat("alpha")
    ops = _operator()
    for client, path in (
        (ops, "/ops/tenants/"),  # web/plain.html
        (ops, "/"),  # 첫 화면(회사 선택·운영)
        (who.client, "/no-such-page/"),  # web/_state.html — 404
        (who.client, "/ops/tenants/"),  # 403
    ):
        assert len(_forms(_page(client, path))) == 1, path
    Tenant.objects.filter(slug="alpha").update(status=Tenant.Status.SUSPENDED)
    blocked = _page(who.client, "/t/alpha/")  # 막힘
    assert 'data-blocked="tenant_forbidden"' in blocked and len(_forms(blocked)) == 1


def test_screens_without_a_login_have_no_logout(client: Client, db: None) -> None:
    for path in ("/", "/no-such-page/", "/t/alpha/"):
        assert _forms(_page(client, path)) == [], path


def test_server_error_screen_reads_neither_user_nor_database() -> None:
    """500 은 DB 가 죽어도 그려진다 — 로그아웃은 「첫 화면으로」를 거쳐 닿는다."""
    body = loader.render_to_string("web/500.html")
    assert _forms(body) == [] and 'href="/">첫 화면으로</a>' in body


# ── 로그아웃 ────────────────────────────────────────────────────────────────────────


def _browser(who: Seat) -> tuple[Client, str]:
    """CSRF 를 검사하는 브라우저와 첫 화면에서 받은 토큰."""
    client = Client(enforce_csrf_checks=True)
    client.force_login(who.user)
    found = TOKEN.search(_page(client, who.url()))
    assert found
    return client, found.group(1)


def _signed_in(client: Client) -> bool:
    return "_auth_user_id" in client.session


def test_logout_is_post_only_and_checks_csrf(db: None) -> None:
    who = seat("alpha")
    client, token = _browser(who)
    assert client.get("/logout/").status_code == 405
    assert client.post("/logout/", headers=PAGE).status_code == 403
    assert _signed_in(client)

    done = client.post("/logout/", {"csrfmiddlewaretoken": token})
    assert done.status_code == 303 and done["Location"] == "/"
    assert not _signed_in(client)
    after = client.get(who.url(), headers=PAGE)
    assert after.status_code in {401, 403} and LOGIN_NEEDED in after.content.decode()

    again = client.post("/logout/", {"csrfmiddlewaretoken": token})  # 두 번 누름·다른 탭
    assert again.status_code == 303 and again["Location"] == "/"
    assert AUTH_HOME in _page(client, "/")


def test_first_screen_points_to_the_auth_server_only_after_logout(db: None) -> None:
    who = seat("alpha")
    assert AUTH_HOME not in _page(Client(), "/")  # 처음 온 사람
    who.client.post("/logout/")
    first = _page(who.client, "/")
    assert AUTH_HOME in first and "로그아웃하세요" in first
    assert _forms(first) == []


def test_other_account_button_logs_out_first(db: None) -> None:
    """초대되지 않은 계정: 로그인 시작으로 곧장 가면 같은 계정으로 되돌아온다."""
    user = User.objects.create(username="n@example.test", email="n@example.test")
    client = Client()
    client.force_login(user)
    (form,) = _forms(_page(client, "/"))
    assert "다른 계정으로 로그인" in form
    client.post("/logout/")
    assert not _signed_in(client) and AUTH_HOME in _page(client, "/")


# ── 다른 탭 ─────────────────────────────────────────────────────────────────────────


def _draft(who: Seat):  # type: ignore[no-untyped-def]
    _load(who)
    (message,) = _paste(who, PHONED)
    assert _step(who, message, "same", candidate="C007", **_card(who, message)).status_code == 303
    return _fresh(who, message)


def test_confirm_on_a_tab_left_open_after_logout_saves_nothing(db: None) -> None:
    who = seat("alpha")
    message = _draft(who)
    who.client.defaults["HTTP_ACCEPT"] = "text/html"
    who.client.post("/logout/")

    refused = _confirm(who, message)

    body = refused.content.decode()
    assert refused.status_code in {401, 403} and LOGIN_NEEDED in body and NOT_SAVED in body
    assert NOT_SAVED not in _page(who.client, who.url())  # 열기만 한 화면에는 없는 말
    assert "next=%2F&" in body or 'next=%2F"' in body  # 보낸 주소로 되돌아오면 405 다
    assert _fresh(who, message).state == message.state


def test_operator_screens_do_not_slip_back_in_through_the_auth_server(db: None) -> None:
    """인증 서버 세션이 남아 있으면 로그인 시작으로 보내는 것만으로 같은 계정이 다시 들어온다."""
    ops = _operator()
    ops.defaults["HTTP_ACCEPT"] = "text/html"
    ops.post("/logout/")

    for response in (
        ops.get("/ops/tenants/"),  # 뒤로 가기
        ops.post("/ops/tenants/", {"name": "새 고객", "slug": "new", "admin_email": ""}),
        ops.post("/invites/1/accept/"),
    ):
        assert response.status_code == 401 and LOGIN_NEEDED in response.content.decode()
    assert not Tenant.objects.filter(slug="new").exists()
    assert Client().get("/ops/tenants/").status_code == 302  # 로그아웃한 적 없으면 전처럼


_IDP = FakeOidcIssuer(
    "https://idp.example.test",
    "test-client",
    "test-only-client-secret",
    id_token_alg="EdDSA",
)


@pytest.fixture
def idp() -> Iterator[FakeOidcIssuer]:
    with use_network(_IDP.network):
        yield _IDP


def _sign_in(client: Client, idp: FakeOidcIssuer, email: str) -> None:
    """키트의 시작 → 콜백 길로 로그인한다(발급자만 가짜)."""
    authorize = client.get("/kit/auth/social/sandcorp/start/?next=/")["Location"]
    idp.tamper["id_token"] = {"email_verified": True}
    query = idp.authorize(authorize, sub=f"sub-{email}", email=email, name=email)
    assert client.get("/kit/auth/social/sandcorp/callback/", query).status_code == 302


def _join(tenant: Tenant, email: str) -> None:
    with with_tenant(tenant):
        members.accept(Invite.objects.get(email=email), User.objects.get(email=email))


def test_a_tab_of_the_previous_person_cannot_save_as_the_next(
    idp: FakeOidcIssuer, db: None
) -> None:
    """로그인 때 CSRF 값이 바뀐다 — 앞사람의 화면에 남은 값은 통하지 않는다."""
    tenant = Tenant.objects.create(slug="alpha", name="alpha 상사")
    with with_tenant(tenant):
        members.invite("first@alpha.example.test", "owner", None)
        members.invite("next@alpha.example.test", "staff", None)
    client = Client(enforce_csrf_checks=True)
    _sign_in(client, idp, "first@alpha.example.test")
    _join(tenant, "first@alpha.example.test")
    found = TOKEN.search(_page(client, "/t/alpha/"))
    assert found
    old_token, old_cookie = found.group(1), client.cookies["csrftoken"].value
    old_mark = _mark(client)
    client.post("/logout/", {"csrfmiddlewaretoken": old_token})
    _sign_in(client, idp, "next@alpha.example.test")
    _join(tenant, "next@alpha.example.test")
    assert client.cookies["csrftoken"].value != old_cookie
    assert _mark(client) != old_mark

    saved = client.post(
        "/t/alpha/", {"csrfmiddlewaretoken": old_token, "text": PHONED}, headers=PAGE
    )
    body = saved.content.decode()
    assert saved.status_code == 403 and NOT_SAVED in body
    assert 'href="/">첫 화면으로</a>' in body and len(_forms(body)) == 1  # 막다른 화면이 아니다
    stale = client.post("/logout/", {"csrfmiddlewaretoken": old_token}, headers=PAGE)
    said = stale.content.decode()
    assert stale.status_code == 403 and len(_forms(said)) == 1 and _signed_in(client)
    assert "로그아웃하지 않았습니다" in said and NOT_SAVED not in said
    fresh = TOKEN.search(said)
    assert fresh
    done = client.post("/logout/", {"csrfmiddlewaretoken": fresh.group(1)})
    assert done.status_code == 303 and not _signed_in(client)
    with with_tenant(tenant):
        assert not Message.objects.exists()


def test_stale_csrf_without_a_login(db: None) -> None:
    client = Client(enforce_csrf_checks=True)
    stale = {"csrfmiddlewaretoken": "x" * 64}
    saved = client.post("/invites/1/accept/", stale, headers=PAGE)
    body = saved.content.decode()
    assert saved.status_code == 403 and LOGIN_NEEDED in body and NOT_SAVED in body
    left = client.post("/logout/", stale, headers=PAGE)  # 이미 나간 사람
    assert left.status_code == 303 and left["Location"] == "/"


# ── 되살린 화면: 로그인 표시 ────────────────────────────────────────────────────────


def _mark(client: Client, path: str = "/t/alpha/") -> str:
    """화면에 실린 표시 — 같은 값이 쿠키에 있다."""
    (mark,) = MARK.findall(_page(client, path))
    assert client.cookies[COOKIE].value == mark
    return str(mark)


def test_every_login_gets_a_new_mark_and_logout_drops_the_cookie(db: None) -> None:
    who = seat("alpha")
    first = _mark(who.client)
    assert len(first) >= 16 and _mark(who.client) == first
    for known in (who.client.session.session_key, who.user.email):
        assert known and known not in first and first not in known
    cookie = who.client.cookies[COOKIE]
    assert not cookie["httponly"] and cookie["samesite"] == "Lax" and not cookie["secure"]

    who.client.force_login(who.user)  # 같은 사람이 다시 로그인
    assert _mark(who.client) != first

    out = who.client.post("/logout/")
    assert out.cookies[COOKIE].value == "" and out.cookies[COOKIE]["max-age"] == 0
    assert MARK.findall(_page(who.client, "/")) == []


def test_mark_cookie_is_secure_when_the_session_cookie_is(db: None) -> None:
    who = seat("alpha")
    with override_settings(SESSION_COOKIE_SECURE=True):
        who.client.get(who.url(), headers=PAGE)
    assert who.client.cookies[COOKIE]["secure"]


def test_a_session_from_before_the_deploy_gets_a_mark(db: None) -> None:
    who = seat("alpha")
    session = who.client.session
    session.pop("ax_login_mark", None)
    session.save()
    who.client.cookies.pop(COOKIE, None)
    assert _mark(who.client)


def test_a_cookie_left_behind_is_dropped_once_nobody_is_logged_in(db: None) -> None:
    client = Client()
    assert COOKIE not in client.get("/", headers=PAGE).cookies
    client.cookies[COOKIE] = "left-behind"
    assert client.get("/", headers=PAGE).cookies[COOKIE]["max-age"] == 0


def test_only_screens_carry_the_mark_and_none_is_no_store(db: None) -> None:
    who = seat("alpha")
    for path in ("/t/alpha/", "/no-such-page/"):
        response = who.client.get(path, headers=PAGE)
        assert MARK.search(response.content.decode()), path
        assert "no-store" not in response.get("Cache-Control", ""), path
    who.client.cookies.pop(COOKIE, None)
    assert COOKIE not in who.client.get("/healthz").cookies
    asset = who.client.get("/assets/ax/ax.css")
    assert COOKIE not in asset.cookies and asset["Cache-Control"] == "no-cache"
    asset.close()


def test_a_posted_screen_can_be_reopened_from_the_browser_copy_after_logout(db: None) -> None:
    """`Vary: Cookie` 가 남으면 로그아웃 뒤 뒤로 가기가 「양식 다시 제출」이 된다."""
    who = seat("alpha")
    who.client.defaults["HTTP_ACCEPT"] = "text/html"
    assert "Cookie" in who.client.get(who.url()).get("Vary", "")
    posted = who.client.post(who.url(), {"text": ""})
    body = posted.content.decode()
    assert posted["Content-Type"].startswith("text/html") and "data-posted" in body
    assert "Cookie" not in posted.get("Vary", "")
    assert "data-posted" not in _page(who.client, who.url())
