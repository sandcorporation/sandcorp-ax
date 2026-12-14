"""빠진 건일 수 있는 줄이 남은 묶음(#458): 직원이 봤다고 하기 전에는 끝나지 않는다."""

from __future__ import annotations

import re

from sandcorp_kit.ai.providers import FakeProvider
from sandcorp_kit.core.context import with_tenant

from accounts.testing import Seat
from intake import confirming, flows
from intake.models import Message
from orders import draft as drafting
from orders.tests.test_card_draft import form
from orders.tests.test_confirm_box import _load, _messages
from orders.tests.test_intake_read import (
    _answer,
    _case,
    _fresh,
    _line,
    _page,
    _post,
    _quote,
    _work,
)

FIRST = "[선우길] [오전 9:00] 복합 열포 010-0000-1007\n"
TEXT = FIRST + "[박말순] [오전 9:10] 석회 두포\n수고하세요"


def _only_first(seat: Seat, text: str = TEXT) -> Message:
    """읽기가 첫 건만 냈다."""
    _load(seat)
    case = _case(1, 1, customer=_quote(1, "선우길", code="C007"), sender=_quote(1, "선우길"))
    case["lines"] = [_line(1, "복합", "F01", "열포", 10)]
    fake = FakeProvider().script(_answer({"cases": [case]}))
    m = _post(seat, fake, text)
    _work(fake)
    return _fresh(seat, m)


def test_the_last_case_ends_only_after_the_lines_are_seen(
    two_tenants: tuple[Seat, Seat],
) -> None:
    a, _ = two_tenants
    m = _only_first(a)
    page = _page(a, m)
    assert "빠진 건이 있을 수 있음" in page
    url = a.url(f"m/{m.pk}/")
    for sent in (
        form(m, a),
        form(m, a, **{"seen-missed": "stale"}),  # 화면이 보인 줄과 다르다
        form(m, a, action="skip"),
    ):
        refused = a.client.post(url, sent)
        assert refused.status_code == 400
        assert "남은 줄을 확인해 주세요." in refused.content.decode()
    assert _fresh(a, m).state == Message.State.PENDING
    found = re.search(r'name="seen-missed" value="(\w+)"', page)
    assert found
    assert a.client.post(url, form(m, a, **{"seen-missed": found[1]})).status_code == 303
    assert _fresh(a, m).state == Message.State.CONFIRMED


def test_slack_cannot_confirm_it(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    m = _only_first(a)
    with with_tenant(a.tenant):
        assert drafting.MISSED_LABEL in flows.of(m).screen_marks(m)
        assert confirming.confirm_draft(m.pk, a.user, via="slack") > 0
    assert _fresh(a, m).state == Message.State.PENDING


def test_greetings_alone_do_not_block(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    m = _only_first(a, FIRST + "수고하세요")
    assert "빠진 건이 있을 수 있음" not in _page(a, m)
    assert a.client.post(a.url(f"m/{m.pk}/"), form(m, a)).status_code == 303


def test_only_the_case_that_ends_the_paste_asks(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    _load(a)
    text = FIRST + "[선우길] [오전 9:05] 비료 두포\n[박말순] [오전 9:10] 석회 두포"
    cases = []
    for line, said, code, qty, value in (
        (1, "복합", "F01", "열포", 10),
        (2, "비료", "F02", "두포", 2),
    ):
        case = _case(line, line, customer=_quote(1, "선우길", code="C007"))
        case["customer"] = _quote(line, "선우길", code="C007")
        case["lines"] = [_line(line, said, code, qty, value)]
        cases.append(case)
    fake = FakeProvider().script(_answer({"cases": cases}))
    _post(a, fake, text)
    _work(fake)
    one, two = _messages(a)
    assert 'name="seen-missed"' not in _page(a, one)
    assert a.client.post(a.url(f"m/{one.pk}/"), form(one, a)).status_code == 303
    assert 'name="seen-missed"' in _page(a, two)
    assert a.client.post(a.url(f"m/{two.pk}/"), form(two, a)).status_code == 400
