"""로그아웃 → 뒤로 가기: 주문 화면이 되살아나지 않는다(#412). 데스크톱·390px, 키보드만.

다른 e2e 의 브라우저로는 볼 수 없다 — Playwright 는 뒤로-앞으로 캐시(bfcache)를 끄고,
요청을 가로채면 HTTP 캐시도 끈다. 여기서는 둘 다 켠 Chrome 으로, 가로채지 않고 본다.
"""

from __future__ import annotations

import os
from collections.abc import Generator
from pathlib import Path

import pytest
from django.db import connections
from playwright.sync_api import Browser, Locator, Page, expect, sync_playwright
from pytest_django import DjangoDbBlocker
from pytest_django.live_server_helper import LiveServer

from accounts.testing import seat
from conftest import call_failed_key
from orders.tests.test_customers import PHONED, _load, _paste

pytestmark = [pytest.mark.e2e, pytest.mark.timeout(3, func_only=True)]

SHOTS = os.environ.get("AX_SHOTS", "")
"""사진을 남길 폴더(눈 확인용). 비우면 찍지 않는다."""


@pytest.fixture(scope="module")
def browser(
    django_db_setup: None, django_db_blocker: DjangoDbBlocker, live_server: LiveServer
) -> Generator[Browser]:
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("DJANGO_ALLOW_ASYNC_UNSAFE", "1")
        with sync_playwright() as playwright:
            chrome = playwright.chromium.launch(
                channel="chrome",
                args=["--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE localhost"],
                ignore_default_args=["--disable-back-forward-cache"],
            )
            with django_db_blocker.unblock():
                warm = chrome.new_page(base_url=live_server.url)
                warm.goto("/warm-up")
                warm.close()
            yield chrome
            chrome.close()
            with django_db_blocker.unblock():
                connections.close_all()


@pytest.fixture(params=[1280, 390], ids=["desktop", "narrow"])
def page(
    browser: Browser,
    live_server: LiveServer,
    transactional_db: None,
    request: pytest.FixtureRequest,
) -> Generator[Page]:
    """주문 초안 하나가 열린 직원의 화면."""
    who = seat("alpha")
    _load(who)
    (message,) = _paste(who, PHONED)
    context = browser.new_context(
        base_url=live_server.url, viewport={"width": request.param, "height": 844}
    )
    session = who.client.cookies["sessionid"].value
    context.add_cookies([{"name": "sessionid", "value": session, "url": live_server.url}])
    context.tracing.start(screenshots=True, snapshots=True)
    opened = context.new_page()
    opened.set_default_timeout(2_500)
    opened.goto(who.url(f"?m={message.pk}"))
    yield opened
    failed = request.node.stash.get(call_failed_key, False)
    trace = Path("test-results") / f"{request.node.name}.zip" if failed else None
    context.tracing.stop(path=trace)
    context.close()


def _tab_to(page: Page, target: Locator) -> None:
    for _ in range(25):
        page.keyboard.press("Tab")
        if target.evaluate("el => el === document.activeElement"):
            return
    raise AssertionError("Tab 으로 닿지 않는다")


def _shot(page: Page, name: str) -> None:
    if SHOTS:
        page.screenshot(path=f"{SHOTS}/{name}-{page.viewport_size['width']}.png")  # type: ignore[index]


def test_back_after_logout_shows_no_order(page: Page) -> None:
    quantity = page.get_by_label("수량")
    expect(quantity).to_be_visible()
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

    page.go_back(wait_until="commit")  # 되살아난 화면에는 load 사건이 없다

    expect(page.get_by_role("heading", name="로그인이 필요합니다")).to_be_visible()
    expect(quantity).to_have_count(0)
    _shot(page, "back")
