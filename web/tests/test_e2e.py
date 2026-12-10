"""e2e 스모크 — 진짜 브라우저(설치된 Chrome)로 띄운 서버를 본다. PR 검사 e2e 잡이 돈다(`-m e2e`)."""

import pytest
from playwright.sync_api import Page, expect

# 시험 하나의 본문 벽시계 한도 3초, 재시도 없음.
pytestmark = [pytest.mark.e2e, pytest.mark.timeout(3, func_only=True)]


def test_health_and_404_page(page: Page) -> None:
    health = page.request.get("/healthz")
    assert health.status == 200
    assert health.json() == {"status": "ok"}

    response = page.goto("/no-such-page/")
    assert response is not None and response.status == 404
    expect(page.get_by_role("heading", name="찾을 수 없습니다")).to_be_visible()
    expect(page.get_by_text("AX 에 없는 주소입니다.")).to_be_visible()
