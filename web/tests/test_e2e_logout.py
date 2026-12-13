"""뒤로·앞으로 가기(#412): 로그인한 동안은 고치던 화면이 그대로 돌아오고, 로그아웃했거나 사람이
바뀌면 보존해 둔 화면은 버려져 되살아나지 않는다. 데스크톱·390px.

다른 e2e 의 브라우저로는 볼 수 없다 — Playwright 는 뒤로-앞으로 캐시(bfcache)를 끄고, 요청을
가로채면 HTTP 캐시도 끈다. 여기서는 가로채지 않고, bfcache 를 켠 Chrome 과 끈 Chrome(HTTP 캐시에서
다시 그리는 길)으로 본다.
"""

from __future__ import annotations

import os
import threading
from collections.abc import Generator, Iterator
from dataclasses import dataclass
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit

import pytest
from django.conf import settings
from django.db import connections
from django.test import Client, override_settings
from playwright.sync_api import Browser, Locator, Page, expect, sync_playwright
from pytest_django import DjangoDbBlocker
from pytest_django.live_server_helper import LiveServer
from sandcorp_kit.auth.discovery import clear_discovery_cache
from sandcorp_kit.auth.models import ExternalIdentity
from sandcorp_kit.auth.outbound import use_network
from sandcorp_kit.auth.testing import FakeOidcIssuer
from sandcorp_kit.core.clock import now

from accounts.testing import Seat, seat
from conftest import call_failed_key
from orders.tests.test_customers import PHONED, _load, _paste
from web.tests.test_logout import _returning_to, _sign_in

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.timeout(3, func_only=True),
    pytest.mark.usefixtures("recorded_drafts"),
]

SHOTS = os.environ.get("AX_SHOTS", "")
"""사진을 남길 폴더(눈 확인용). 비우면 찍지 않는다."""

SENDER = "길동농장"
"""업무 화면에만 있는 글 — 로그아웃 뒤에는 어디에도 보이면 안 된다."""

# 로그인한 화면이 bfcache 에서 되살아나면(pageshow persisted) 화면의 스크립트보다 먼저
# 그때의 가림을 적는다. 다시 읽어도 남게 sessionStorage 에. 로그인 안 한 화면은 되살아나도 된다.
RESTORED = """addEventListener("pageshow", (event) => {
  if (event.persisted && document.querySelector("script[data-mark]")) {
    sessionStorage.axRestored = getComputedStyle(document.body).visibility;
    sessionStorage.axRestoredAt = (sessionStorage.axRestoredAt || "") + location.pathname + " ";
  }
});"""
# 로그아웃을 누른 화면이 떠나기 시작하는 순간 보이던 상태를 적는다.
LEFT = """addEventListener("submit", (event) => {
  if (event.target.getAttribute("action") !== "/logout/") return;
  addEventListener("beforeunload", () => {
    sessionStorage.axLeft ||= getComputedStyle(document.body).visibility;
  });
});"""
# 실패 화면이 한 번이라도 뜨면 적는다 — 이동 중인 화면은 locator 로 볼 수 없다.
SAW_HALTED = """() => new MutationObserver(() => {
  if (document.getElementById("halted-h")) sessionStorage.axHalted = "1";
}).observe(document.body, { childList: true })"""
NO_CHANNEL = "delete window.BroadcastChannel;"
NO_COOKIES = 'Object.defineProperty(document, "cookie", { get: () => "" });'
NAVIGATION = "performance.getEntriesByType('navigation')[0].type"


@pytest.fixture(scope="module")
def chromes(
    django_db_setup: None, django_db_blocker: DjangoDbBlocker, live_server: LiveServer
) -> Generator[dict[str, Browser]]:
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("DJANGO_ALLOW_ASYNC_UNSAFE", "1")
        with sync_playwright() as playwright:
            # 127.0.0.1 은 가짜 인증 서버 — 앱(localhost)과 출처·사이트가 다르다.
            rules = "MAP * ~NOTFOUND, EXCLUDE localhost, EXCLUDE 127.0.0.1"
            args = [f"--host-resolver-rules={rules}"]
            launched = {
                "bfcache": playwright.chromium.launch(
                    channel="chrome",
                    args=args,
                    ignore_default_args=["--disable-back-forward-cache"],
                ),
                "http-cache": playwright.chromium.launch(channel="chrome", args=args),
            }
            with django_db_blocker.unblock():
                for chrome in launched.values():
                    warm = chrome.new_page(base_url=live_server.url)
                    warm.goto("/warm-up")
                    warm.close()
            yield launched
            for chrome in launched.values():
                chrome.close()
            with django_db_blocker.unblock():
                connections.close_all()


@dataclass
class Screen:
    page: Page
    who: Seat
    inbox: str
    """주문 초안 하나가 열린 확인할 건."""


def _cookie(client: Client, url: str) -> list[dict[str, str]]:
    return [{"name": "sessionid", "value": client.cookies["sessionid"].value, "url": url}]


def _screen(
    chromes: dict[str, Browser],
    live_server: LiveServer,
    request: pytest.FixtureRequest,
    width: int,
    kind: str,
) -> Generator[Screen]:
    who = seat("alpha")
    _load(who)
    (message,) = _paste(who, PHONED)
    context = chromes[kind].new_context(
        base_url=live_server.url, viewport={"width": width, "height": 844}
    )
    context.add_cookies(_cookie(who.client, live_server.url))  # type: ignore[arg-type]
    context.add_init_script(RESTORED)
    context.add_init_script(LEFT)
    context.tracing.start(screenshots=True, snapshots=True)
    opened = context.new_page()
    opened.set_default_timeout(2_500)
    screen = Screen(opened, who, who.url(f"?m={message.pk}"))
    opened.goto(screen.inbox)
    yield screen
    failed = request.node.stash.get(call_failed_key, False)
    trace = Path("test-results") / f"{request.node.name}.zip" if failed else None
    context.tracing.stop(path=trace)
    context.close()


@pytest.fixture(params=[1280, 390], ids=["desktop", "narrow"])
def signed_in(
    chromes: dict[str, Browser],
    live_server: LiveServer,
    transactional_db: None,
    request: pytest.FixtureRequest,
) -> Generator[Screen]:
    """bfcache 를 켠 Chrome 의 직원 화면."""
    yield from _screen(chromes, live_server, request, request.param, "bfcache")


@pytest.fixture(
    params=[(1280, "bfcache"), (390, "bfcache"), (1280, "http-cache"), (390, "http-cache")],
    ids=["desktop-bfcache", "narrow-bfcache", "desktop-http", "narrow-http"],
)
def either(
    chromes: dict[str, Browser],
    live_server: LiveServer,
    transactional_db: None,
    request: pytest.FixtureRequest,
) -> Generator[Screen]:
    yield from _screen(chromes, live_server, request, *request.param)


@pytest.fixture(params=["bfcache", "http-cache"])
def unreadable(
    chromes: dict[str, Browser],
    live_server: LiveServer,
    transactional_db: None,
    request: pytest.FixtureRequest,
) -> Generator[Screen]:
    """화면의 스크립트가 쿠키를 읽지 못하는 브라우저."""
    for screen in _screen(chromes, live_server, request, 1280, request.param):
        screen.page.add_init_script(NO_COOKIES)
        screen.page.reload()
        yield screen


def _back(page: Page) -> None:
    page.go_back(wait_until="commit")  # 되살아난 화면에는 load 사건이 없다


def _forward(page: Page) -> None:
    page.go_forward(wait_until="commit")


def _restored(page: Page) -> str | None:
    """되살아난 로그인 화면이 그 순간 보이던 상태 — 되살아난 적이 없으면 None."""
    return page.evaluate("sessionStorage.getItem('axRestored')")  # type: ignore[no-any-return]


def _log_out(page: Page) -> None:
    page.evaluate("""() => document.querySelector('form[action="/logout/"]').requestSubmit()""")
    expect(page.get_by_role("link", name="로그인", exact=True)).to_be_visible()


def _blocked_confirm(page: Page) -> Locator:
    """수량을 비우고 확인 — POST 응답으로 그려지는 400 화면."""
    page.get_by_label("수량").fill("")
    page.get_by_label("비고").fill("문 앞에")
    with page.expect_response(lambda r: r.request.method == "POST") as sent:
        page.get_by_role("button", name="확인", exact=True).click()
    assert sent.value.status == 400
    page.wait_for_load_state()
    return page.get_by_label("비고")


def _nothing_of_theirs(page: Page) -> None:
    expect(page.get_by_text(SENDER)).to_have_count(0)
    expect(page.get_by_label("수량")).to_have_count(0)


def _login_needed(page: Page) -> None:
    expect(page.get_by_role("heading", name="로그인이 필요합니다")).to_be_visible()
    _nothing_of_theirs(page)


def _shot(page: Page, name: str) -> None:
    if SHOTS:
        page.screenshot(path=f"{SHOTS}/{name}-{page.viewport_size['width']}.png")  # type: ignore[index]


def _tab_to(page: Page, target: Locator) -> None:
    for _ in range(25):
        page.keyboard.press("Tab")
        if target.evaluate("el => el === document.activeElement"):
            return
    raise AssertionError("Tab 으로 닿지 않는다")


# ── 로그인한 동안 ───────────────────────────────────────────────────────────────────


def test_back_while_signed_in_keeps_what_was_typed(signed_in: Screen) -> None:
    page = signed_in.page
    page.get_by_label("수량").fill("77")
    page.locator("#paste").fill("붙여넣던 글")
    page.goto(signed_in.who.url("customers/"))

    _back(page)

    expect(page.get_by_label("수량")).to_have_value("77")
    expect(page.locator("#paste")).to_have_value("붙여넣던 글")
    expect(page.get_by_label("수량")).to_be_visible()
    assert _restored(page) is not None  # 다시 받은 것이 아니라 되살아났다


def test_back_to_a_blocked_confirm_shows_that_screen_again(signed_in: Screen) -> None:
    page = signed_in.page
    note = _blocked_confirm(page)
    page.goto(signed_in.who.url("customers/"))

    _back(page)

    expect(note).to_have_value("문 앞에")
    expect(note).to_be_visible()
    expect(page.get_by_label("수량")).to_have_value("")


def test_a_message_leaves_a_visible_tab_alone(signed_in: Screen) -> None:
    page = signed_in.page
    page.get_by_label("수량").fill("77")
    page.evaluate("new BroadcastChannel('ax-login').onmessage = () => { window.axHeard = true }")
    other = page.context.new_page()
    other.goto(signed_in.who.url("customers/"))

    _log_out(other)

    page.wait_for_function("() => window.axHeard")
    expect(page.get_by_label("수량")).to_have_value("77")
    expect(page.get_by_label("수량")).to_be_visible()


def test_a_browser_whose_script_cannot_read_cookies_reloads_once(unreadable: Screen) -> None:
    page = unreadable.page
    page.goto(unreadable.who.url("customers/"))

    _back(page)

    page.wait_for_function(f"() => {NAVIGATION} === 'reload'")
    expect(page.get_by_label("수량")).to_be_visible()


# ── 로그아웃·다른 사람 ──────────────────────────────────────────────────────────────


def test_back_and_forward_after_logout_show_nothing(either: Screen) -> None:
    page = either.page
    page.goto(either.who.url("customers/"))
    _log_out(page)

    _back(page)  # 거래처
    _login_needed(page)
    _back(page)  # 확인할 건
    _login_needed(page)
    _forward(page)
    _login_needed(page)
    _forward(page)
    expect(page.get_by_role("link", name="로그인", exact=True)).to_be_visible()
    _back(page)
    _login_needed(page)
    assert _restored(page) is None


def test_without_broadcast_channel_a_restored_screen_is_hidden_and_refetched(
    signed_in: Screen,
) -> None:
    page = signed_in.page
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.add_init_script(NO_CHANNEL)
    page.goto(signed_in.who.url("customers/"))
    _log_out(page)

    _back(page)

    _login_needed(page)
    assert _restored(page) == "hidden" and errors == []


def test_back_after_logout_to_a_posted_screen_shows_nothing(either: Screen) -> None:
    page = either.page
    _blocked_confirm(page)
    page.goto(either.who.url("customers/"))
    _log_out(page)

    _back(page)
    _login_needed(page)
    _back(page)  # POST 응답 화면 — 다시 보내지 않고 첫 화면으로

    expect(page.get_by_role("link", name="로그인", exact=True)).to_be_visible()
    _nothing_of_theirs(page)
    assert _restored(page) is None


def test_back_after_another_person_signs_in_shows_nothing_of_the_first(
    either: Screen, live_server: LiveServer
) -> None:
    page = either.page
    other = seat("bravo")
    page.goto(either.who.url("customers/"))
    page.context.add_cookies(_cookie(other.client, live_server.url))  # type: ignore[arg-type]
    page.goto(other.url())  # 같은 브라우저의 다음 사람

    refused = page.get_by_role("heading", name="이 회사 공간을 쓸 수 없습니다")
    _back(page)
    expect(refused).to_be_visible()
    _nothing_of_theirs(page)
    _back(page)
    expect(refused).to_be_visible()
    _nothing_of_theirs(page)
    assert _restored(page) is None


def _account_menu(page: Page) -> tuple[Locator, Locator]:
    """계정 메뉴를 여는 단추와 그 안의 [로그아웃]."""
    if page.viewport_size["width"] < 720:  # type: ignore[index]
        opener, holder = page.get_by_role("button", name="더보기"), page.get_by_role("dialog")
    else:
        opener = page.locator("summary.ax-acct-btn")
        holder = page.get_by_role("group", name="계정")
    return opener, holder.get_by_role("button", name="로그아웃")


def test_logout_by_keyboard(signed_in: Screen) -> None:
    page = signed_in.page
    opener, button = _account_menu(page)
    opener.focus()
    page.keyboard.press("Enter")
    _tab_to(page, button)
    _shot(page, "menu")
    page.keyboard.press("Enter")
    expect(page.get_by_role("link", name="로그인", exact=True)).to_be_visible()
    _shot(page, "first")

    _back(page)

    _login_needed(page)
    _shot(page, "back")


# ── 인증 서버까지 로그아웃(#414) ───────────────────────────────────────────────────


class _AuthServer(ThreadingHTTPServer):
    """다른 출처의 가짜 인증 서버 로그아웃 끝점. ID 토큰 힌트가 있으면 바로 돌려보내고, 없으면
    확인 화면을 낸다. 로그인 화면도 여기다."""

    daemon_threads = True

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), _AuthHandler)
        self.url = f"http://127.0.0.1:{self.server_address[1]}"
        self.asked: list[dict[str, str]] = []
        self.answer = threading.Event()
        """내려 두면 로그아웃 끝점이 답을 미룬다."""
        self.answer.set()
        self.signed_in = True
        """인증 서버의 로그인. 없으면 힌트 없는 요청도 묻지 않고 돌려보낸다."""


class _AuthHandler(BaseHTTPRequestHandler):
    server: _AuthServer

    def do_GET(self) -> None:
        query = dict(parse_qsl(urlsplit(self.path).query))
        if urlsplit(self.path).path == "/oauth/authorize":
            return self._page(200, "<h1>인증 서버 로그인</h1>")
        if "post_logout_redirect_uri" not in query:
            return self._page(404, "")
        self.server.asked.append(query)
        self.server.answer.wait(2)
        to = query["post_logout_redirect_uri"]
        if "state" in query:  # 등록한 주소 뒤에 붙여 돌려준다(RP-Initiated Logout)
            to += "?" + urlencode({"state": query["state"]})
        if "id_token_hint" in query or not self.server.signed_in:
            return self._go(to)
        back = escape(to)
        self._page(
            200,
            f'<form method="post"><input type="hidden" name="to" value="{back}">'
            "<button>로그아웃 확인</button></form>",
        )

    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers["Content-Length"])).decode()
        self._go(dict(parse_qsl(body))["to"])

    def _go(self, to: str) -> None:
        self.send_response(303)
        self.send_header("Location", to)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _page(self, status: int, body: str) -> None:
        sent = f"<!doctype html><meta charset=utf-8><title>auth</title>{body}".encode()
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(sent)))
        self.end_headers()
        self.wfile.write(sent)

    def log_message(self, format: str, *args: object) -> None:
        pass


@pytest.fixture(scope="module")
def auth_server() -> Iterator[_AuthServer]:
    server = _AuthServer()
    serving = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05})
    serving.start()
    yield server
    server.shutdown()
    serving.join()
    server.server_close()


@pytest.fixture
def idp(auth_server: _AuthServer, live_server: LiveServer) -> Iterator[FakeOidcIssuer]:
    """돌아올 주소를 적은 배포와, 로그아웃 끝점이 `auth_server` 인 발급자."""
    issuer = FakeOidcIssuer(
        "https://idp.example.test",
        "test-client",
        "test-only-client-secret",
        id_token_alg="EdDSA",
    )
    issuer.end_session_endpoint = f"{auth_server.url}/oauth/logout"
    auth_server.asked.clear()
    auth_server.answer.set()
    auth_server.signed_in = True
    kit = settings.SANDCORP_KIT
    local = {"ALLOW": [auth_server.url, live_server.url]}  # http 는 여기 적은 출처만
    clear_discovery_cache()
    with (
        override_settings(SANDCORP_KIT=kit | {"OUTBOUND": local}),
        use_network(issuer.network),
        _returning_to(f"{live_server.url}/"),
    ):
        yield issuer
    clear_discovery_cache()


def _link(screen: Screen, idp: FakeOidcIssuer) -> None:
    ExternalIdentity.objects.create(
        user=screen.who.user,
        provider="sandcorp",
        provider_sub=f"sub-{screen.who.user.email}",
        issuer=idp.issuer,
        linked_at=now(),
    )


def _press_log_out(page: Page) -> None:
    page.evaluate("""() => document.querySelector('form[action="/logout/"]').requestSubmit()""")


def _first_screen(page: Page, live_server: LiveServer) -> None:
    expect(page).to_have_url(f"{live_server.url}/")
    expect(page.get_by_role("link", name="로그인", exact=True)).to_be_visible()


def test_logout_goes_through_the_auth_server_to_the_first_screen(
    idp: FakeOidcIssuer, auth_server: _AuthServer, signed_in: Screen, live_server: LiveServer
) -> None:
    page = signed_in.page
    _link(signed_in, idp)
    client = Client()
    _sign_in(client, idp, signed_in.who.user.email)
    page.context.add_cookies(_cookie(client, live_server.url))  # type: ignore[arg-type]
    page.goto(signed_in.who.url("api/messages"))  # 주문 글이 든 JSON 도 남지 않는다
    expect(page.locator("body")).to_contain_text("items")
    page.goto(signed_in.inbox)

    _press_log_out(page)

    _first_screen(page, live_server)
    expect(page.get_by_role("status")).to_have_text("로그아웃했습니다.")
    (asked,) = auth_server.asked
    assert asked["id_token_hint"] and asked["client_id"] == "test-client"
    _back(page)
    _login_needed(page)
    _back(page)
    expect(page.locator("body")).not_to_contain_text("items")
    _nothing_of_theirs(page)


@pytest.mark.parametrize("steps", [1, 2], ids=["pressed", "earlier"])
def test_back_from_the_auth_servers_confirm_screen_shows_nothing(
    idp: FakeOidcIssuer, auth_server: _AuthServer, signed_in: Screen, steps: int
) -> None:
    """ID 토큰이 없는 옛 세션 — 앱의 로그아웃 화면이 한 번도 뜨지 않은 채 뒤로 간다.
    한 칸은 누른 화면, 두 칸(뒤로 단추를 길게 눌러)은 그 앞 화면이다."""
    page = signed_in.page
    _link(signed_in, idp)
    page.goto(signed_in.who.url("customers/"))
    page.goto(signed_in.inbox)
    opener, button = _account_menu(page)
    opener.click()

    button.dblclick()  # 두 번 눌러도 인증 서버로 가는 길이 끊기지 않는다

    expect(page.get_by_role("button", name="로그아웃 확인")).to_be_visible()
    (asked,) = auth_server.asked
    assert "id_token_hint" not in asked

    page.evaluate(f"history.go(-{steps})")

    _login_needed(page)
    assert page.evaluate("sessionStorage.axLeft") == "hidden"  # 누른 화면은 가리고 떠났다
    # 앞선 화면은 누를 때 버려졌다. 누른 화면만 가려진 채 되살아난다.
    assert _restored(page) == ("hidden" if steps == 1 else None)


def test_back_to_a_screen_posted_after_logout_is_not_a_browser_error(
    idp: FakeOidcIssuer, auth_server: _AuthServer, either: Screen
) -> None:
    """나간 뒤 옛 탭의 [확인] → 「로그인이 필요합니다」 → [로그인] → 뒤로(`ERR_CACHE_MISS`)."""
    idp.authorize_url = f"{auth_server.url}/oauth/authorize"
    page = either.page
    other = page.context.new_page()
    other.goto(either.who.url("customers/"))
    _log_out(other)
    page.get_by_role("button", name="확인", exact=True).click()
    expect(page.get_by_role("heading", name="로그인이 필요합니다")).to_be_visible()
    page.get_by_role("link", name="로그인", exact=True).click()
    expect(page.get_by_role("heading", name="인증 서버 로그인")).to_be_visible()
    page.context.clear_cookies()  # 인증 서버에서 다시 로그인하고 오면 쿠키가 바뀌어 있다

    _back(page)

    expect(page.get_by_role("heading", name="로그인이 필요합니다")).to_be_visible()
    _nothing_of_theirs(page)


# ── 답이 오기 전의 [멈춤](#417) ─────────────────────────────────────────────────


def _stop(page: Page) -> None:
    """브라우저의 [멈춤]."""
    page.context.new_cdp_session(page).send("Page.stopLoading")


def _halted(page: Page) -> Locator:
    """빈 화면도 옛 업무 화면도 아니다. 다시 로그아웃하는 단추."""
    heading = page.get_by_role("heading", name="로그아웃을 마치지 못했습니다")
    expect(heading).to_be_visible()
    _nothing_of_theirs(page)
    expect(page).to_have_title("AX")  # 탭 제목에도 회사 이름이 남지 않는다
    return page.get_by_role("button", name="다시 로그아웃")


@pytest.mark.parametrize("how", ["click", "enter"])
def test_stopping_logout_before_it_arrives_offers_it_again(
    idp: FakeOidcIssuer,
    auth_server: _AuthServer,
    signed_in: Screen,
    live_server: LiveServer,
    how: str,
) -> None:
    """첫 누름에서 3초 안에 다시 눌러도 나간다. 사람처럼 눌러야 한다 — `requestSubmit()` 은 누른
    단추가 없어 `ax.js` 의 두 번 보내기 잠금을 지나친다."""
    page = signed_in.page
    _link(signed_in, idp)
    opener, button = _account_menu(page)
    opener.click()
    held: list[object] = []
    page.route("**/logout/", lambda route: held.append(route))  # 서버에 닿지 않게 붙잡는다

    def press(on: Locator) -> None:
        if how == "click":
            on.click()
        else:
            on.press("Enter")

    with page.expect_request("**/logout/"):
        press(button)

    _stop(page)
    again = _halted(page)
    _shot(page, "stopped")
    page.unroute("**/logout/")
    press(again)

    expect(page.get_by_role("button", name="로그아웃 확인")).to_be_visible()


def _stopped_on_the_way_to_the_auth_server(
    screen: Screen, idp: FakeOidcIssuer, auth_server: _AuthServer, live_server: LiveServer
) -> Page:
    """앱은 로그아웃을 끝냈고 인증 서버의 답이 늦어 [멈춤]을 누른 화면."""
    page = screen.page
    _link(screen, idp)
    client = Client()
    _sign_in(client, idp, screen.who.user.email)
    page.context.add_cookies(_cookie(client, live_server.url))  # type: ignore[arg-type]
    page.goto(screen.inbox)
    auth_server.answer.clear()
    with page.expect_request(f"{auth_server.url}/oauth/logout**"):
        _press_log_out(page)
    _stop(page)
    auth_server.answer.set()
    return page


def test_first_screen_after_a_stopped_logout_does_not_claim_the_auth_server(
    idp: FakeOidcIssuer, auth_server: _AuthServer, signed_in: Screen, live_server: LiveServer
) -> None:
    page = _stopped_on_the_way_to_the_auth_server(signed_in, idp, auth_server, live_server)
    _halted(page)

    page.goto("/")  # 주소창으로

    expect(page.get_by_role("status")).to_contain_text("로그인 서버에는 로그인이 남아 있을 수")
    _shot(page, "unsure")


def test_logging_out_again_after_stopping_finishes_at_the_auth_server(
    idp: FakeOidcIssuer, auth_server: _AuthServer, signed_in: Screen, live_server: LiveServer
) -> None:
    page = _stopped_on_the_way_to_the_auth_server(signed_in, idp, auth_server, live_server)

    _halted(page).click()
    page.get_by_role("button", name="로그아웃 확인").click()

    _first_screen(page, live_server)
    expect(page.get_by_role("status")).to_have_text("로그아웃했습니다.")


def test_logout_on_an_old_tab_after_another_tab_logged_out_needs_no_login(
    idp: FakeOidcIssuer, auth_server: _AuthServer, signed_in: Screen, live_server: LiveServer
) -> None:
    old = signed_in.page
    _link(signed_in, idp)
    client = Client()
    _sign_in(client, idp, signed_in.who.user.email)
    old.context.add_cookies(_cookie(client, live_server.url))  # type: ignore[arg-type]
    old.goto(signed_in.inbox)
    other = old.context.new_page()
    other.goto(signed_in.inbox)
    _press_log_out(other)
    _first_screen(other, live_server)
    auth_server.signed_in = False

    old.bring_to_front()
    _press_log_out(old)

    _first_screen(old, live_server)
    expect(old.get_by_role("status")).to_have_text("로그아웃했습니다.")
    assert "id_token_hint" not in auth_server.asked[-1]


def test_logout_while_another_screen_is_loading_does_not_say_it_failed(
    idp: FakeOidcIssuer, auth_server: _AuthServer, signed_in: Screen, live_server: LiveServer
) -> None:
    """앞 이동이 끊기는 것을 로그아웃이 끊긴 것으로 읽으면 거짓 실패 화면에서 두 번 보낸다."""
    page = signed_in.page
    _link(signed_in, idp)
    opener, button = _account_menu(page)
    opener.click()
    box = button.bounding_box()
    assert box
    page.evaluate(SAW_HALTED)
    held: list[object] = []
    page.route("**/customers/", lambda route: held.append(route))  # 느린 화면
    with page.expect_request("**/customers/"):
        page.evaluate(f"setTimeout(() => location.assign('{signed_in.who.url('customers/')}'))")
    auth_server.answer.clear()

    with page.expect_request(f"{auth_server.url}/oauth/logout**"):
        # 이동 중인 화면에는 locator 가 닿지 않아 자리를 눌러 둔다.
        page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)

    auth_server.answer.set()
    page.get_by_role("button", name="로그아웃 확인").click()
    _first_screen(page, live_server)
    assert page.evaluate("sessionStorage.getItem('axHalted')") is None
    assert len(auth_server.asked) == 1
