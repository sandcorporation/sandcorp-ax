"""로그인한 사람은 어느 화면에서든 로그아웃할 수 있고, 로그아웃하면 브라우저에 남은 화면으로도
아무것도 못 한다(#412).

근본 원인: 키트에 `POST /kit/auth/logout/` 은 있었지만 화면이 그것을 부르는 곳이 없었다.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from urllib.parse import parse_qsl, urlsplit

import pytest
from django.conf import settings
from django.contrib.auth.models import User
from django.contrib.sessions.models import Session
from django.template import loader
from django.test import Client, override_settings
from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.auth.discovery import clear_discovery_cache
from sandcorp_kit.auth.models import ExternalIdentity
from sandcorp_kit.auth.outbound import use_network
from sandcorp_kit.auth.testing import FakeOidcIssuer
from sandcorp_kit.core.clock import now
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
LOGIN_NEEDED = 'data-blocked="unauthenticated"'
NOT_SAVED = "저장하지 않았습니다"
COOKIE = "ax_login_mark"
END_SESSION = "https://idp.example.test/oauth/logout"
BACK = "https://ax.example.test/"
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


def test_other_account_button_logs_out_first(db: None) -> None:
    """초대되지 않은 계정: 로그인 시작으로 곧장 가면 같은 계정으로 되돌아온다."""
    user = User.objects.create(username="n@example.test", email="n@example.test")
    client = Client()
    client.force_login(user)
    (form,) = _forms(_page(client, "/"))
    assert "다른 계정으로 로그인" in form
    client.post("/logout/")
    assert not _signed_in(client) and "로그아웃하세요" not in _page(client, "/")


_IDP = FakeOidcIssuer(
    "https://idp.example.test",
    "test-client",
    "test-only-client-secret",
    id_token_alg="EdDSA",
)


@pytest.fixture
def idp() -> Iterator[FakeOidcIssuer]:
    clear_discovery_cache()  # 발견 문서는 프로세스에 10분 남는다
    _IDP.end_session_endpoint = END_SESSION
    with use_network(_IDP.network):
        yield _IDP
    _IDP.tamper.clear()
    clear_discovery_cache()


def _sign_in(client: Client, idp: FakeOidcIssuer, email: str) -> None:
    """키트의 시작 → 콜백 길로 로그인한다(발급자만 가짜)."""
    authorize = client.get("/kit/auth/social/sandcorp/start/?next=/")["Location"]
    idp.tamper["id_token"] = {"email_verified": True}
    query = idp.authorize(authorize, sub=f"sub-{email}", email=email, name=email)
    assert client.get("/kit/auth/social/sandcorp/callback/", query).status_code == 302


# ── 인증 서버 로그아웃(#414) ───────────────────────────────────────────────────────


@contextmanager
def _returning_to(address: str) -> Iterator[None]:
    """제공자 설정에 돌아올 주소를 적은 배포."""
    kit = settings.SANDCORP_KIT
    provider = kit["AUTH"]["PROVIDERS"]["sandcorp"] | {"post_logout_redirect_uri": address}
    auth = kit["AUTH"] | {"PROVIDERS": {"sandcorp": provider}}
    with override_settings(SANDCORP_KIT=kit | {"AUTH": auth}):
        yield


def _member(email: str = "first@alpha.example.test") -> Tenant:
    tenant = Tenant.objects.create(slug="alpha", name="alpha 상사")
    with with_tenant(tenant):
        members.invite(email, "owner", None)
    return tenant


def _logged_in_through_the_auth_server(idp: FakeOidcIssuer) -> Client:
    tenant = _member()
    client = Client()
    _sign_in(client, idp, "first@alpha.example.test")
    _join(tenant, "first@alpha.example.test")
    return client


def _log_out(client: Client) -> str:
    """로그아웃하고 보낸 곳. 어느 갈래든 앱 세션은 지워지고 안내 표시는 남는다."""
    done = client.post("/logout/")
    assert done.status_code == 303 and done["Cache-Control"] == "no-store"
    assert not _signed_in(client) and "kit_auth_id_token" not in client.session
    assert client.session["ax_logged_out"] is True
    return str(done["Location"])


def _query(address: str) -> dict[str, str]:
    assert address.startswith(f"{END_SESSION}?")
    return dict(parse_qsl(urlsplit(address).query))


def test_logout_goes_through_the_auth_server_with_the_id_token(
    idp: FakeOidcIssuer, db: None, caplog: pytest.LogCaptureFixture
) -> None:
    with _returning_to(BACK):
        client = _logged_in_through_the_auth_server(idp)
        token = client.session["kit_auth_id_token"]
        caplog.set_level(logging.DEBUG)
        sent = _query(_log_out(client))
        first = _page(client, "/")

    assert sent.pop("state")
    assert sent == {
        "id_token_hint": token,
        "client_id": "test-client",
        "post_logout_redirect_uri": BACK,  # 등록한 글자 그대로
    }
    kept = [r.getMessage() for r in caplog.records]
    kept.append(str(list(AuditEvent.objects.values())))
    kept += [first, str(dict(client.session))]
    assert not [text for text in kept if token in text or END_SESSION in text]
    assert "로그아웃하세요" not in first and _forms(first) == []


def test_a_session_from_before_the_deploy_is_sent_without_a_hint(
    idp: FakeOidcIssuer, db: None
) -> None:
    """ID 토큰이 없는 세션 — 인증 서버가 확인 화면을 띄운다."""
    who = seat("alpha")
    ExternalIdentity.objects.create(
        user=who.user, provider="sandcorp", provider_sub="s", issuer=idp.issuer, linked_at=now()
    )
    with _returning_to(BACK):
        sent = _query(_log_out(who.client))
    assert sent.pop("state")
    assert sent == {"client_id": "test-client", "post_logout_redirect_uri": BACK}


@pytest.mark.parametrize("branch", ["no-endpoint", "discovery-fails", "not-configured"])
def test_logout_ends_the_app_session_when_there_is_nowhere_to_go(
    idp: FakeOidcIssuer, db: None, branch: str
) -> None:
    with _returning_to(BACK) if branch != "not-configured" else nullcontext():
        client = _logged_in_through_the_auth_server(idp)
        clear_discovery_cache()
        if branch == "no-endpoint":
            idp.end_session_endpoint = None
        elif branch == "discovery-fails":
            idp.tamper["network_down"] = True
        assert _log_out(client) == "/"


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
        assert response.status_code in {401, 403} and LOGIN_NEEDED in response.content.decode()
    assert not Tenant.objects.filter(slug="new").exists()
    assert Client().get("/ops/tenants/").status_code == 302  # 로그아웃한 적 없으면 전처럼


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


def test_a_tab_of_another_company_says_nothing_was_saved(db: None) -> None:
    """다른 회사 사람으로 바뀐 뒤 옛 탭에서 보낸 것 — 테넌트 문지기가 CSRF 검사보다 먼저 막는다."""
    who, other = seat("alpha"), seat("bravo")
    saved = other.client.post(who.url(), {"text": PHONED}, headers=PAGE)
    body = saved.content.decode()
    assert saved.status_code == 403 and 'data-blocked="tenant_forbidden"' in body
    assert NOT_SAVED in body
    assert NOT_SAVED not in _page(other.client, who.url())


def test_message_json_is_not_kept_by_the_browser(db: None) -> None:
    who = seat("alpha")
    for path in ("api/messages", "api/pastes"):
        response = who.client.get(who.url(path))
        assert response.status_code == 200 and response["Cache-Control"] == "no-store", path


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


def test_a_posted_screen_without_a_login_can_be_reopened_too(db: None) -> None:
    """나간 뒤 옛 탭의 [확인] → [로그인] → 뒤로 가기가 `ERR_CACHE_MISS` 가 되지 않는다."""
    who = seat("alpha")
    who.client.post("/logout/")
    posted = who.client.post(who.url(), {"text": PHONED}, headers=PAGE)
    # 401 답은 브라우저가 저장하지 않아 403 이다.
    assert posted.status_code == 403 and LOGIN_NEEDED in posted.content.decode()
    assert "Cookie" not in posted.get("Vary", "")


# ── 로그아웃하고 돌아온 첫 화면(#417) ──────────────────────────────────────────────

LOGGED_OUT = "로그아웃했습니다."
APP_ONLY = "AX에서 로그아웃했습니다. 로그인 서버에는 로그인이 남아 있을 수 있습니다."
ENDED = "AX 로그인은 이미 끝나 있었습니다. 로그인 서버에는 로그인이 남아 있을 수 있습니다."
RETRY_HINT = "끝내려면 로그인한 뒤 다시 로그아웃하세요."
SAID = re.compile(r'role="status"[^>]*><span>([^<]*)</span>')


def _said(client: Client) -> list[str]:
    return [str(text) for text in SAID.findall(_page(client, "/"))]


def _come_back(client: Client, state: str) -> None:
    """인증 서버가 돌려보낸 주소. 값은 주소에 남지 않는다."""
    back = client.get("/", {"state": state}, headers=PAGE)
    assert back.status_code == 303 and back["Location"] == "/"


def test_first_screen_says_logged_out_once_when_the_auth_server_sent_us_back(
    idp: FakeOidcIssuer, db: None
) -> None:
    with _returning_to(BACK):
        client = _logged_in_through_the_auth_server(idp)
        _come_back(client, _query(_log_out(client))["state"])
        assert _said(client) == [LOGGED_OUT]
    assert _said(client) == []


@pytest.mark.parametrize("came_back_with", [None, "forged"])
def test_first_screen_without_the_right_state_does_not_claim_the_auth_server(
    idp: FakeOidcIssuer, db: None, came_back_with: str | None
) -> None:
    """인증 서버에서 끝내기 전에 주소창으로 왔거나, 남이 만든 주소."""
    with _returning_to(BACK):
        client = _logged_in_through_the_auth_server(idp)
        state = _query(_log_out(client))["state"]
        if came_back_with:
            _come_back(client, came_back_with)
        assert _said(client) == [APP_ONLY]
        assert _said(client) == []  # 한 번만
        _come_back(client, state)  # 늦게라도 확인 화면을 마치고 돌아오면
        assert _said(client) == [LOGGED_OUT]


def test_every_logout_has_its_own_state(idp: FakeOidcIssuer, db: None) -> None:
    with _returning_to(BACK):
        client = _logged_in_through_the_auth_server(idp)
        first = _query(_log_out(client))["state"]
        second = _query(client.post("/logout/")["Location"])["state"]
        assert first != second
        _come_back(client, first)  # 앞 값은 더는 맞지 않는다
        assert LOGGED_OUT not in _said(client)


def test_an_old_tab_after_logout_does_not_ask_to_log_in_again(
    idp: FakeOidcIssuer, db: None
) -> None:
    """다른 탭에서 인증 서버까지 나간 뒤 — 옛 탭의 단추도 인증 서버에 묻고 온다."""
    with _returning_to(BACK):
        client = _logged_in_through_the_auth_server(idp)
        _come_back(client, _query(_log_out(client))["state"])
        assert _said(client) == [LOGGED_OUT]
        sent = _query(client.post("/logout/")["Location"])
        assert "id_token_hint" not in sent and sent["post_logout_redirect_uri"] == BACK
        _come_back(client, sent["state"])
        assert _said(client) == [LOGGED_OUT]


def test_first_screen_does_not_claim_the_auth_server_was_logged_out(db: None) -> None:
    client = seat("alpha").client
    client.post("/logout/")
    assert _said(client) == [APP_ONLY]


def test_logout_on_a_tab_whose_app_session_ended_goes_to_the_auth_server(
    idp: FakeOidcIssuer, db: None
) -> None:
    with _returning_to(BACK):
        client = _logged_in_through_the_auth_server(idp)
        Session.objects.all().delete()  # 앱 세션만 만료 — 인증 서버 쪽은 모른다
        sent = _query(client.post("/logout/")["Location"])
        assert "id_token_hint" not in sent
        assert _said(client) == [f"{ENDED} {RETRY_HINT}"]  # 돌아오기 전에는 모른다
        _come_back(client, sent["state"])
        assert _said(client) == [LOGGED_OUT]


@pytest.mark.parametrize("branch", ["not-configured", "discovery-fails"])
def test_logout_on_an_ended_tab_with_nowhere_to_go_says_so(
    idp: FakeOidcIssuer, db: None, branch: str
) -> None:
    with _returning_to(BACK) if branch != "not-configured" else nullcontext():
        client = _logged_in_through_the_auth_server(idp)
        Session.objects.all().delete()
        clear_discovery_cache()
        idp.tamper["network_down"] = branch == "discovery-fails"
        assert client.post("/logout/")["Location"] == "/"
        hint = f" {RETRY_HINT}" if branch != "not-configured" else ""
        assert _said(client) == [ENDED + hint]


def test_logout_with_a_stale_csrf_value_after_the_login_ended_says_so(db: None) -> None:
    client = Client(enforce_csrf_checks=True)
    client.post("/logout/", {"csrfmiddlewaretoken": "x" * 64}, headers=PAGE)
    assert _said(client) == [ENDED]


def test_a_stale_csrf_value_after_the_login_ended_goes_to_the_auth_server_too(
    idp: FakeOidcIssuer, db: None
) -> None:
    client = Client(enforce_csrf_checks=True)
    with _returning_to(BACK):
        done = client.post("/logout/", {"csrfmiddlewaretoken": "x" * 64}, headers=PAGE)
        sent = _query(done["Location"])
    assert done.status_code == 303 and "id_token_hint" not in sent and sent["state"]


def test_a_made_up_notice_cookie_shows_nothing(db: None) -> None:
    client = Client()
    client.cookies["ax_left"] = "<b>x</b>"
    assert _said(client) == []


def test_blocked_screen_shows_the_status_it_was_answered_with(db: None) -> None:
    who = seat("alpha")
    who.client.post("/logout/")
    for response, status in (
        (who.client.get(who.url(), headers=PAGE), 401),
        (who.client.post(who.url(), {"text": PHONED}, headers=PAGE), 403),
    ):
        assert response.status_code == status
        assert f'aria-hidden="true">{status}</span>' in response.content.decode()
