"""두 번 누른 둘째는 나가지 않고, 뒤로 가기로 되살아난 화면은 다시 보낼 수 있다(#395)."""

from __future__ import annotations

import pytest
from playwright.sync_api import Page, Route, expect
from pytest_django.live_server_helper import LiveServer

from accounts.testing import seat
from orders.tests.test_customers import PHONED, _card, _load, _paste, _step
from orders.tests.test_e2e_stale_card import _open

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.timeout(3, func_only=True),
    pytest.mark.usefixtures("recorded_drafts"),
]


@pytest.mark.parametrize(
    ("button", "said"),
    [('button[value="confirm"]', "확인했습니다"), ('button[value="same"]', "맞춤 끝")],
)
def test_the_second_press_is_not_sent(
    page: Page, live_server: LiveServer, transactional_db: None, button: str, said: str
) -> None:
    who = seat("alpha")
    _load(who)
    (m,) = _paste(who, PHONED)
    if "confirm" in button:
        assert _step(who, m, "same", candidate="C007", **_card(who, m)).status_code == 303
    _open(page, live_server, who, m)
    waiting: list[Route] = []

    def hold_back(route: Route) -> None:
        """POST 는 붙들어 둔다 — 둘째를 누를 때 첫 화면이 아직 떠 있다."""
        if route.request.method == "POST":
            waiting.append(route)
        else:
            route.continue_()

    page.route(f"**/m/{m.pk}/**", hold_back)
    page.get_by_label("수량").fill("77")
    spot = page.locator(button)
    spot.scroll_into_view_if_needed()
    box = spot.bounding_box()
    assert box
    with page.expect_request(lambda r: r.method == "POST"):
        # `locator.click` 은 붙들린 이동이 끝나기를 기다려서 마우스로 두 번 누른다.
        page.mouse.dblclick(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    page.context.cookies()  # 뒤따라온 요청 사건까지 받는다(화면은 이동 중이라 evaluate 는 멈춘다)
    # 서버는 온 차례대로 처리하고, 브라우저는 마지막 요청의 답을 본다.
    answers = [route.fetch(max_redirects=0) for route in waiting]
    waiting[-1].fulfill(response=answers[-1])

    expect(page.get_by_text(said)).to_be_visible()
    expect(page.get_by_text("저장하지 않았습니다")).to_have_count(0)
    expect(page.get_by_text("들어가지 않았습니다")).to_have_count(0)
    assert len(waiting) == 1


def test_a_restored_page_can_send_again(
    page: Page, live_server: LiveServer, transactional_db: None
) -> None:
    who = seat("alpha")
    _load(who)
    (m,) = _paste(who, PHONED)
    _open(page, live_server, who, m)
    posts: list[str] = []
    page.route(
        f"**/m/{m.pk}/**",
        lambda route: (
            route.fulfill(status=204)  # 204 면 화면은 그대로 남는다
            if route.request.method == "POST"
            else route.continue_()
        ),
    )
    page.on("request", lambda r: posts.append(r.url) if r.method == "POST" else None)
    hold = page.locator('button[value="hold"]')
    with page.expect_request(lambda r: r.method == "POST"):
        hold.click()
    hold.click()
    assert len(posts) == 1

    page.evaluate("dispatchEvent(new PageTransitionEvent('pageshow', {persisted: true}))")
    with page.expect_request(lambda r: r.method == "POST"):
        hold.click()
    assert len(posts) == 2


def test_a_stopped_request_unlocks_the_button_after_a_moment(
    page: Page, live_server: LiveServer, transactional_db: None
) -> None:
    who = seat("alpha")
    _load(who)
    (m,) = _paste(who, PHONED)
    page.clock.install()
    _open(page, live_server, who, m)
    posts: list[str] = []
    page.route(
        f"**/m/{m.pk}/**",
        lambda route: (
            route.fulfill(status=204)  # 답 없이 끝난 요청 — 브라우저에서 멈춘 화면처럼 남는다
            if route.request.method == "POST"
            else route.continue_()
        ),
    )
    page.on("request", lambda r: posts.append(r.url) if r.method == "POST" else None)
    hold = page.locator('button[value="hold"]')
    with page.expect_request(lambda r: r.method == "POST"):
        hold.click()
    hold.click()
    assert len(posts) == 1

    page.clock.fast_forward(5_000)
    with page.expect_request(lambda r: r.method == "POST"):
        hold.click()
    assert len(posts) == 2
