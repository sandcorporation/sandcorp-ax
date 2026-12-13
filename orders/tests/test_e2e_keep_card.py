"""다른 화면에 다녀와도 고치던 값이 남는다(#422). 남으면 안 되는 때는 버린다."""

from __future__ import annotations

import re

import pytest
from playwright.sync_api import Page, expect
from pytest_django.live_server_helper import LiveServer
from sandcorp_kit.core.context import with_tenant

from accounts.testing import Seat, seat
from intake.models import Message
from orders import customers
from orders.models import OrderLine
from orders.tests.test_customers import HEAD, PHONED, _card, _load, _paste
from orders.tests.test_e2e_stale_card import _open
from orders.tests.test_stale_card import _press
from proposals.models import CustomerProposal, ProposalMessage

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.timeout(3, func_only=True),
    pytest.mark.usefixtures("recorded_drafts"),
]

# 동명 거래처(김영수 둘)의 두 줄 주문 — 고르고, 줄을 빼고, 비고를 적는다.
TWIN = HEAD + "[김영수] [오전 9:00] 점적 4롤\n석회고토 3포"
NOTE = "후문에 내려 주세요"
KEPT = "저장하지 않은 값"
LOST = "그 사이 바뀌어"
STORED = "Object.keys(sessionStorage).filter((k) => k.startsWith('ax-keep:')).length"


@pytest.mark.parametrize("width", [1280, 390])
def test_picked_values_stay_after_looking_at_other_screens(
    page: Page, live_server: LiveServer, transactional_db: None, width: int
) -> None:
    who = seat("alpha")
    _load(who)
    (m, _) = _paste(who, TWIN + "\n" + PHONED.removeprefix(HEAD))
    page.set_viewport_size({"width": width, "height": 844})
    _open(page, live_server, who, m)
    page.get_by_role("radio", name=re.compile("010-0000-1012")).check()
    page.get_by_role("checkbox", name="2줄 빼기").check()
    page.get_by_label("수량").first.fill("7")
    page.get_by_label("배송일", exact=True).fill("2026-04-20")
    page.get_by_label("비고").fill(NOTE)

    page.get_by_role("link", name=re.compile("^2번 ")).click()
    expect(page.get_by_role("heading", name=re.compile("2번"))).to_be_visible()
    page.goto(who.url("prices/"))
    page.goto(who.url(f"?m={m.pk}"))

    expect(page.get_by_text(KEPT)).to_be_visible()
    expect(page.get_by_role("radio", name=re.compile("010-0000-1012"))).to_be_checked()
    expect(page.get_by_role("checkbox", name="2줄 빼기")).to_be_checked()
    expect(page.get_by_label("수량").first).to_have_value("7")
    expect(page.get_by_label("비고")).to_have_value(NOTE)
    page.locator('button[value="confirm"]').click()
    expect(page.get_by_text("확인했습니다")).to_be_visible()
    with with_tenant(who.tenant):
        [line] = OrderLine.objects.all()
    assert (line.customer_code, int(line.qty), str(line.delivery_on)) == ("C012", 7, "2026-04-20")
    assert NOTE in line.note
    assert page.evaluate(STORED) == 0


def test_kept_values_are_dropped_after_another_edit_a_new_login_or_logout(
    page: Page, live_server: LiveServer, transactional_db: None
) -> None:
    who = seat("alpha")
    other = seat("alpha", email="second@example.test")
    _load(who)
    (m,) = _paste(who, TWIN)
    _open(page, live_server, who, m)
    page.evaluate(  # 같은 로그인에서 다른 회사로 건너왔을 때 남아 있던 것
        "sessionStorage.setItem(`ax-keep:${document.querySelector('script[data-mark]').dataset.mark}"
        ":beta:1`, '{}')"
    )
    page.get_by_label("비고").fill(NOTE)
    page.goto(who.url("prices/"))
    assert page.evaluate(STORED) == 1
    assert _press(other, m, _card(other, m) | {"note": "뒷문"}, "hold").status_code == 303

    page.goto(who.url(f"?m={m.pk}"))

    expect(page.get_by_text(LOST)).to_be_visible()
    expect(page.get_by_label("비고")).to_have_value("뒷문")
    page.get_by_label("비고").fill(NOTE)
    assert page.evaluate(STORED) == 1
    other.client.cookies.clear()
    other.client.force_login(other.user)
    _open(page, live_server, other, m)  # 같은 탭에 다른 사람
    expect(page.get_by_label("비고")).to_have_value("뒷문")
    assert page.evaluate(STORED) == 0
    page.get_by_label("비고").fill(NOTE)
    page.get_by_role("group", name="계정").or_(page.locator(".ax-acct-btn")).first.click()
    page.get_by_role("button", name="로그아웃").first.click()
    expect(page.get_by_label("비고")).to_have_count(0)
    page.goto(f"{live_server.url}/healthz")
    assert page.evaluate(STORED) == 0


def _leave_and_return(page: Page, who: Seat, m: Message) -> None:
    page.goto(who.url("prices/"))
    page.goto(who.url(f"?m={m.pk}"))


def _confirm(page: Page) -> None:
    page.locator('button[value="confirm"]').click()
    page.wait_for_load_state()


def _ledger(who: Seat) -> list[tuple[str, str, int, str]]:
    with with_tenant(who.tenant):
        rows = OrderLine.objects.order_by("item_raw").values_list("item_raw", "code", "qty", "note")
        return [(raw, code, int(qty), note) for raw, code, qty, note in rows]


TWO = "[김영수] [오전 9:00] 점적 4롤\n석회고토 3포"
THREE = "[김영수] [오전 9:00] 점적 4롤\n석회고토 3포\n상토 5포"


@pytest.mark.parametrize(
    ("text", "drop", "added", "left"),
    [
        (TWO, 1, False, [("석회고토 3포", "F04", 3, "점적 4롤")]),
        (TWO, 2, False, [("점적 4롤", "M03", 4, "석회고토 3포")]),
        (TWO, 1, True, [("석회고토 3포", "F04", 3, "점적 4롤")]),
        (THREE, 2, False, [("상토 5포", "M05", 5, ""), ("점적 4롤", "M03", 4, "")]),
    ],
    ids=["first", "second", "after-add-line", "middle-of-three"],
)
def test_values_of_a_blocked_drop_return_to_their_own_lines(
    page: Page,
    live_server: LiveServer,
    transactional_db: None,
    text: str,
    drop: int,
    added: bool,
    left: list[tuple[str, str, int, str]],
) -> None:
    """줄을 빼고 확인이 막힌 뒤 다녀와도 값이 다른 줄에 들어가지 않는다 — 뺀 줄은 빼기로 남는다."""
    who = seat("alpha")
    _load(who)
    (m,) = _paste(who, HEAD + text)
    _open(page, live_server, who, m)
    if added:  # 「줄 더하기」로 저장한 뒤, 채우지 않은 빈 줄까지 둔 채 막힌다
        page.get_by_role("button", name="줄 더하기").click()
        page.wait_for_load_state()
    page.get_by_role("checkbox", name=f"{drop}줄 빼기").check()
    _confirm(page)  # 동명이라 거래처가 비어 막힌다
    expect(page.get_by_text("확인하지 못했습니다")).to_be_visible()

    _leave_and_return(page, who, m)

    expect(page.get_by_text(KEPT)).to_be_visible()
    expect(page.get_by_text(LOST)).to_be_hidden()
    expect(page.get_by_role("checkbox", name=f"{drop}줄 빼기")).to_be_checked()
    if added:
        page.get_by_role("checkbox", name="3줄 빼기").check()
    page.get_by_role("radio", name=re.compile("010-0000-1012")).check()
    _confirm(page)
    expect(page.get_by_text("확인했습니다")).to_be_visible()
    got = _ledger(who)
    assert [x[:3] for x in got] == [x[:3] for x in left]
    for (*_, note), (*_, gone) in zip(got, left, strict=True):
        assert note.count("뺀 줄:") >= 1 and (not gone or note.count(f"뺀 줄: {gone}") == 1)


def _no_proposals(who: Seat) -> None:
    with with_tenant(who.tenant):
        ProposalMessage.objects.all().delete()
        CustomerProposal.objects.all().delete()


@pytest.mark.parametrize(
    ("picked", "radio"), [("C012", True), ("C005", False)], ids=["candidate", "other"]
)
def test_a_picked_customer_follows_the_select_that_became_candidates(
    page: Page, live_server: LiveServer, transactional_db: None, picked: str, radio: bool
) -> None:
    who = seat("alpha")
    _load(who)
    (m,) = _paste(who, HEAD + "[모르는곳] [오전 9:00] 점적 4롤")
    _no_proposals(who)
    _open(page, live_server, who, m)
    page.locator('form.ax-draft select[name="customer"]').select_option(picked)
    page.goto(who.url("prices/"))
    with with_tenant(who.tenant):  # 떠난 사이 AI 거래처 후보가 왔다
        Message.objects.filter(pk=m.pk).update(ai={"customer": ["C007", "C012"]})

    page.goto(who.url(f"?m={m.pk}"))

    expect(page.get_by_text(KEPT)).to_be_visible()
    expect(page.get_by_text(LOST)).to_be_hidden()
    if radio:
        expect(page.locator(f'input[name="customer"][value="{picked}"]')).to_be_checked()
    else:
        expect(page.locator('select[name="customer_other"]')).to_have_value(picked)
    _confirm(page)
    assert [x[:3] for x in _ledger(who)] == [("점적 4롤", "M03", 4)]
    with with_tenant(who.tenant):
        assert OrderLine.objects.get().customer_code == picked


@pytest.mark.parametrize(
    ("confirmed", "picked", "radio"),
    [(("C011", "C012"), "C012", True), (("C011",), "C012", False)],
    ids=["candidate", "other"],
)
def test_a_picked_customer_follows_the_radios_that_became_a_proposal(
    page: Page,
    live_server: LiveServer,
    transactional_db: None,
    confirmed: tuple[str, ...],
    picked: str,
    radio: bool,
) -> None:
    """고른 값은 제안 패널의 후보·「다른 거래처」에 넣을 뿐 「같음」을 누르지 않는다."""
    who = seat("alpha")
    _load(who)
    for minute, code in enumerate(confirmed):  # 같은 보낸 이의 확인 이력
        old = _paste(who, HEAD + f"[김영수] [오전 8:0{minute}] 점적 {minute + 1}롤")[-1]
        _no_proposals(who)
        assert _press(who, old, _card(who, old) | {"customer": code}, "confirm").status_code == 303
    m = _paste(who, HEAD + "[김영수] [오전 9:05] 석회고토 3포")[-1]
    _no_proposals(who)
    _open(page, live_server, who, m)
    page.get_by_role("radio", name=re.compile("010-0000-1012")).check()
    page.goto(who.url("prices/"))
    with with_tenant(who.tenant):  # 떠난 사이 제안이 붙어 거래처 칸이 패널로 바뀐다
        assert customers.consider(Message.objects.get(pk=m.pk))

    page.goto(who.url(f"?m={m.pk}"))

    expect(page.get_by_text(KEPT)).to_be_visible()
    expect(page.get_by_text(LOST)).to_be_hidden()
    if radio:
        expect(page.locator(f'input[name="candidate"][value="{picked}"]')).to_be_checked()
    else:
        expect(page.locator('select[name="other"]')).to_be_visible()  # 접힌 칸은 펼친다
        expect(page.locator('select[name="other"]')).to_have_value(picked)
    with with_tenant(who.tenant):
        assert CustomerProposal.objects.get().state == "proposed"


def test_a_value_with_no_field_to_return_to_is_announced(
    page: Page, live_server: LiveServer, transactional_db: None
) -> None:
    who = seat("alpha")
    _load(who)
    (m,) = _paste(who, TWIN)
    _open(page, live_server, who, m)
    page.get_by_label("수량").first.fill("7")
    page.evaluate(  # 지금 화면에 없는 칸에 고친 값이 남아 있다
        "(() => { const k = Object.keys(sessionStorage).find((x) => x.startsWith('ax-keep:'));"
        " const kept = JSON.parse(sessionStorage.getItem(k));"
        " kept.items.push({ form: 'card', name: 'gone-field', of: '', value: 'x' });"
        " sessionStorage.setItem(k, JSON.stringify(kept)); })()"
    )
    _leave_and_return(page, who, m)

    expect(page.get_by_text(LOST)).to_be_visible()
    expect(page.get_by_label("수량").first).to_have_value("7")
