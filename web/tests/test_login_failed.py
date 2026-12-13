"""로그인 콜백이 거절되면 사람이 읽는 화면이 나오고 거기서 다시 로그인한다(#418).

근본 원인: 키트 `social_callback` 은 성공했을 때만 `next` 로 보내고 거절은 API 오류 JSON 으로
답하는데, 앱의 막힘 화면은 401·403 의 정해진 code 만 화면으로 바꿨다.

키트의 시작 → 콜백 길을 그대로 지난다(발급자만 가짜).
"""

from __future__ import annotations

import html
import re
from datetime import timedelta
from urllib.parse import parse_qsl, urlsplit

import pytest
from django.test import Client
from sandcorp_kit.auth.discovery import clear_discovery_cache
from sandcorp_kit.auth.testing import FakeOidcIssuer
from sandcorp_kit.core.clock import FixedClock, now, use_clock

from web.tests import test_logout
from web.tests.test_logout import PAGE, _member

START = "/kit/auth/social/sandcorp/start/"
CALLBACK = "/kit/auth/social/sandcorp/callback/"
WANTED = "/t/alpha/customers/?q=1"
RETRY = re.compile(r'<a class="sc-btn" href="([^"]+)">([^<]+)</a>')
idp = test_logout.idp  # 가짜 발급자 fixture
INTERNAL = (
    "social_login_failed",
    "identity_not_linked",
    "unknown_provider",
    "invalid_args",
    "소셜",
    "reason",
)


def _begin(client: Client, idp: FakeOidcIssuer, next_url: str = WANTED) -> dict[str, str]:
    """시작 → 제공자에서 돌아온 콜백 질의."""
    authorize = client.get(START, {"next": next_url}, headers=PAGE)["Location"]
    idp.tamper["id_token"] = {"email_verified": True}
    return idp.authorize(authorize, sub="s1", email="x@example.test", name="x")


def _screen(response: object, status: int, query: dict[str, str]) -> tuple[str, str]:
    """거절 화면을 확인하고 (본문, 다시 로그인 주소)."""
    assert response.status_code == status  # type: ignore[attr-defined]
    assert response["Content-Type"].startswith("text/html")  # type: ignore[index]
    body = response.content.decode()  # type: ignore[attr-defined]
    for secret in (query.get("code"), query.get("state")):  # 주소의 값은 어디에도 없다
        assert not secret or secret not in body, secret
    seen = re.sub(r"<(script|style|template)\b.*?</\1>|<[^>]*>", " ", body, flags=re.S)
    assert not [name for name in INTERNAL if name in seen]
    found = RETRY.search(body)
    assert found and "로그인" in found.group(2)
    assert f'class="ax-state-code ax-mono" aria-hidden="true">{status}<' in body
    return body, html.unescape(found.group(1))


def _next(href: str) -> str:
    assert urlsplit(href).path == START
    return dict(parse_qsl(urlsplit(href).query))["next"]


@pytest.mark.parametrize(
    ("branch", "said"),
    [
        ("expired", "시간이 너무 지났습니다"),
        ("state", "로그인을 마치지 못했습니다"),
        ("denied", "로그인 서버가 로그인을 허락하지 않았습니다"),
        ("exchange", "로그인을 마치지 못했습니다"),
    ],
)
def test_refused_callback_is_a_screen_that_logs_in_again(
    idp: FakeOidcIssuer,
    client: Client,
    db: None,
    branch: str,
    said: str,
) -> None:
    query = _begin(client, idp)
    if branch == "state":
        _begin(client, idp, "/t/alpha/")  # 다른 탭의 시작이 앞 시도를 지운다
    sent = {
        "expired": query,
        "state": query,
        "denied": {"state": query["state"], "error": "access_denied"},
        "exchange": query | {"code": "forged-code"},
    }[branch]
    later = timedelta(seconds=601 if branch == "expired" else 0)
    with use_clock(FixedClock(now() + later)):
        refused = client.get(CALLBACK, sent, headers=PAGE)

    body, href = _screen(refused, 400, query | sent)
    assert said in body
    assert _next(href) == WANTED


def test_logging_in_again_goes_where_it_was_going(
    idp: FakeOidcIssuer,
    client: Client,
    db: None,
) -> None:
    _member("first@alpha.example.test")
    query = _begin(client, idp)
    denied = {"state": query["state"], "error": "access_denied"}
    _, href = _screen(client.get(CALLBACK, denied, headers=PAGE), 400, query)

    authorize = client.get(href, headers=PAGE)["Location"]
    idp.tamper["id_token"] = {"email_verified": True}
    query = idp.authorize(authorize, sub="s1", email="first@alpha.example.test", name="x")
    done = client.get(CALLBACK, query, headers=PAGE)

    assert done.status_code == 302 and done["Location"] == WANTED


def test_unlinked_account_keeps_where_it_was_going(
    idp: FakeOidcIssuer,
    client: Client,
    db: None,
) -> None:
    query = _begin(client, idp)
    body, href = _screen(client.get(CALLBACK, query, headers=PAGE), 401, query)
    assert "연결된 계정이 없습니다" in body and _next(href) == WANTED


@pytest.mark.parametrize(
    "next_url", ["https://elsewhere.example.test/", "//elsewhere.example.test/", "/\\elsewhere", ""]
)
def test_login_again_never_leaves_the_app(
    idp: FakeOidcIssuer,
    client: Client,
    db: None,
    next_url: str,
) -> None:
    query = _begin(client, idp, next_url)
    sent = {"state": query["state"], "error": "access_denied", "next": next_url}
    refused = client.get(CALLBACK, sent, headers=PAGE)
    body, href = _screen(refused, 400, query)
    assert _next(href) == "/" and "elsewhere" not in body


def test_next_in_the_callback_address_is_not_used(
    idp: FakeOidcIssuer,
    client: Client,
    db: None,
) -> None:
    query = _begin(client, idp)
    sent = {"state": query["state"], "error": "access_denied", "next": "/ops/tenants/"}
    refused = client.get(CALLBACK, sent, headers=PAGE)
    assert _next(_screen(refused, 400, query)[1]) == WANTED
    forged = client.get(CALLBACK, sent | {"state": "x"}, headers=PAGE)
    assert _next(_screen(forged, 400, query)[1]) == "/"  # 모르는 state
    stranger = Client().get(CALLBACK, sent, headers=PAGE)
    assert _next(_screen(stranger, 400, query)[1]) == "/"  # 다른 브라우저의 state


def test_two_tabs_each_go_back_to_their_own_address(
    idp: FakeOidcIssuer,
    client: Client,
    db: None,
) -> None:
    first = _begin(client, idp, "/t/alpha/customers/")
    second = _begin(client, idp, "/t/alpha/prices/")
    for query, wanted in ((first, "/t/alpha/customers/"), (second, "/t/alpha/prices/")):
        refused = client.get(CALLBACK, query, headers=PAGE)
        assert _next(_screen(refused, 400, query)[1]) == wanted


def test_only_a_few_starts_are_remembered(
    idp: FakeOidcIssuer,
    client: Client,
    db: None,
) -> None:
    queries = [_begin(client, idp, f"/t/alpha/?n={n}") for n in range(6)]
    assert len(client.session["ax_login_next"]) == 5
    for query, wanted in ((queries[0], "/"), (queries[1], "/t/alpha/?n=1")):
        refused = client.get(CALLBACK, query, headers=PAGE)
        assert _next(_screen(refused, 400, query)[1]) == wanted


def test_refusals_before_the_callback_are_screens_too(
    idp: FakeOidcIssuer,
    client: Client,
    db: None,
) -> None:
    for path, status in (
        (f"{START}?intent=link", 400),
        ("/kit/auth/social/nobody/start/", 404),
    ):
        _screen(client.get(path, headers=PAGE), status, {})
    clear_discovery_cache()
    idp.tamper["network_down"] = True
    body, href = _screen(client.get(START, {"next": WANTED}, headers=PAGE), 400, {})
    assert "로그인 서버에 연결하지 못했습니다" in body and _next(href) == WANTED


def test_callers_that_do_not_ask_for_a_page_still_get_json(
    idp: FakeOidcIssuer,
    client: Client,
    db: None,
) -> None:
    query = _begin(client, idp)
    refused = client.get(CALLBACK, query | {"state": "x"}, headers={"Accept": "application/json"})
    assert refused.status_code == 400 and refused.json()["error"] == "social_login_failed"
    assert refused.json()["reason"] == "state"
