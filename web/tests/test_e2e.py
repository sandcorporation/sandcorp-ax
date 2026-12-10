"""e2e 스모크 — 진짜 브라우저(설치된 Chrome)로 띄운 서버를 본다. PR 검사 e2e 잡이 돈다(`-m e2e`)."""

from collections.abc import Generator
from pathlib import Path

import pytest
from django.db import connections
from playwright.sync_api import Browser, Page, expect, sync_playwright
from pytest_django import DjangoDbBlocker
from pytest_django.live_server_helper import LiveServer

from conftest import call_failed_key

# 시험 하나의 본문 벽시계 한도 3초, 재시도 없음.
pytestmark = [pytest.mark.e2e, pytest.mark.timeout(3, func_only=True)]


@pytest.fixture(scope="module")
def browser(django_db_setup: None, django_db_blocker: DjangoDbBlocker) -> Generator[Browser]:
    # Playwright 동기 API 는 이 스레드에 이벤트 루프를 둔다. 시험 DB 는 루프 전에 만들고
    # 루프 안의 연결은 여기서 닫는다.
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("DJANGO_ALLOW_ASYNC_UNSAFE", "1")
        with sync_playwright() as playwright:
            chrome = playwright.chromium.launch(
                channel="chrome",
                # 시험은 바깥에 나가지 않는다 — 브라우저 스스로의 요청도 이름을 못 푼다.
                args=["--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE localhost"],
            )
            yield chrome
            chrome.close()
            with django_db_blocker.unblock():
                connections.close_all()


@pytest.fixture
def page(
    browser: Browser, live_server: LiveServer, request: pytest.FixtureRequest
) -> Generator[Page]:
    context = browser.new_context(base_url=live_server.url)
    context.route(lambda url: not url.startswith(live_server.url), lambda route: route.abort())
    context.tracing.start(screenshots=True, snapshots=True)
    opened = context.new_page()
    opened.set_default_timeout(2_500)
    yield opened
    # 추적 파일은 실패한 시험만 남긴다.
    failed = request.node.stash.get(call_failed_key, False)
    trace = Path("test-results") / f"{request.node.name}.zip" if failed else None
    context.tracing.stop(path=trace)
    context.close()


def test_health_and_404_page(page: Page) -> None:
    health = page.request.get("/healthz")
    assert health.status == 200
    assert health.json() == {"status": "ok"}

    response = page.goto("/no-such-page/")
    assert response is not None and response.status == 404
    expect(page.get_by_role("heading", name="찾을 수 없습니다")).to_be_visible()
    expect(page.get_by_text("AX 에 없는 주소입니다.")).to_be_visible()
