"""뒤로·앞으로 가기(#412): 로그인한 동안은 고치던 화면이 그대로 돌아오고, 로그아웃했거나 사람이
바뀌면 보존해 둔 화면은 버려져 되살아나지 않는다. 데스크톱·390px.

다른 e2e 의 브라우저로는 볼 수 없다 — Playwright 는 뒤로-앞으로 캐시(bfcache)를 끄고, 요청을
가로채면 HTTP 캐시도 끈다. 여기서는 가로채지 않고, bfcache 를 켠 Chrome 과 끈 Chrome(HTTP 캐시에서
다시 그리는 길)으로 본다.
"""

from __future__ import annotations

import os
from collections.abc import Generator
from dataclasses import dataclass
from pathlib import Path

import pytest
from django.db import connections
from django.test import Client
from playwright.sync_api import Browser, Locator, Page, expect, sync_playwright
from pytest_django import DjangoDbBlocker
from pytest_django.live_server_helper import LiveServer

from accounts.testing import Seat, seat
from conftest import call_failed_key
from orders.tests.test_customers import PHONED, _load, _paste

pytestmark = [pytest.mark.e2e, pytest.mark.timeout(3, func_only=True)]

SHOTS = os.environ.get("AX_SHOTS", "")
"""사진을 남길 폴더(눈 확인용). 비우면 찍지 않는다."""

SENDER = "길동농장"
"""업무 화면에만 있는 글 — 로그아웃 뒤에는 어디에도 보이면 안 된다."""

# 로그인한 화면이 bfcache 에서 되살아나면(pageshow persisted) 화면의 스크립트보다 먼저
# 그때의 가림을 적는다. 다시 읽어도 남게 sessionStorage 에. 로그인 안 한 화면은 되살아나도 된다.
RESTORED = """addEventListener("pageshow", (event) => {
  if (event.persisted && document.querySelector("script[data-mark]"))
    sessionStorage.axRestored = getComputedStyle(document.body).visibility;
});"""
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
            args = ["--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE localhost"]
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


def test_logout_by_keyboard(signed_in: Screen) -> None:
    page = signed_in.page
    narrow = page.viewport_size["width"] < 720  # type: ignore[index]
    opener = (
        page.get_by_role("button", name="더보기") if narrow else page.locator("summary.ax-acct-btn")
    )
    opener.focus()
    page.keyboard.press("Enter")
    holder = page.get_by_role("dialog") if narrow else page.get_by_role("group", name="계정")
    button = holder.get_by_role("button", name="로그아웃")
    _tab_to(page, button)
    _shot(page, "menu")
    page.keyboard.press("Enter")
    expect(page.get_by_role("link", name="로그인", exact=True)).to_be_visible()
    expect(page.get_by_role("link", name="인증 서버")).to_be_visible()
    _shot(page, "first")

    _back(page)

    _login_needed(page)
    _shot(page, "back")
