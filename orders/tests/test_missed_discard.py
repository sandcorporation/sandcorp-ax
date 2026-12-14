"""새 거래처를 버려 묶음이 끝날 때(#460): 빠진 건일 수 있는 줄을 봤다고 하기 전에는 아무것도
버리지 않는다."""

from __future__ import annotations

import re

from sandcorp_kit.ai.providers import FakeProvider
from sandcorp_kit.core.context import with_tenant

from accounts.testing import Seat
from intake.models import Message
from orders.tests.test_card_draft import form
from orders.tests.test_confirm_box import _load, _messages
from orders.tests.test_intake_read import _answer, _case, _line, _post, _quote, _work
from proposals.models import CustomerProposal

LEFT = "[박말순] [오전 9:10] 석회 두포\n수고하세요"
TEXT = f"[들녘농원] [오전 9:00] 복합 열포\n{LEFT}"


def _new_customer(seat: Seat, *texts: str) -> list[Message]:
    """글마다 읽기가 앞의 새 손님 주문만 냈다. 모두 한 제안에 묶인다."""
    for text in texts:
        case = _case(1, 1, party={"name": _quote(1, "들녘농원")})
        items = _answer({"lines": [_line(1, "복합", "F01", "열포", 10)]})
        fake = FakeProvider().script(_answer({"cases": [case]}), items)
        _post(seat, fake, text)
        _work(fake)  # 건
        _work(fake)  # 품목
    messages = _messages(seat)
    with with_tenant(seat.tenant):
        assert CustomerProposal.objects.get().state == "proposed"
    url = seat.url(f"m/{messages[0].pk}/customer/")
    assert seat.client.post(url, {"step": "new"}).status_code == 303
    return messages


def _card(seat: Seat, m: Message) -> str:
    return seat.client.get(seat.url(f"?m={m.pk}")).content.decode()


def _discard_on_card(seat: Seat, m: Message, **extra: str):  # type: ignore[no-untyped-def]
    sent = form(m, seat, step="discard", **extra)
    return seat.client.post(seat.url(f"m/{m.pk}/customer/"), sent)


def _discard_on_writes(seat: Seat, **extra: str):  # type: ignore[no-untyped-def]
    with with_tenant(seat.tenant):
        proposal = CustomerProposal.objects.get().pk
    data = {"action": "discard", "proposal": proposal, **extra}
    return seat.client.post(seat.url("writes/customers/"), data)


def _asked(seat: Seat) -> str:
    with with_tenant(seat.tenant):
        proposal = CustomerProposal.objects.get().pk
    return seat.client.get(seat.url(f"writes/customers/?act=discard&p={proposal}")).content.decode()


def _seen(page: str) -> str:
    found = re.search(r'name="seen-missed" value="(\w+)"', page)
    assert found
    return found[1]


def _states(seat: Seat) -> list[str]:
    with with_tenant(seat.tenant):
        return [CustomerProposal.objects.get().state] + [
            m.state for m in Message.objects.order_by("paste__pasted_at", "position")
        ]


def test_discard_on_the_card_waits_until_the_lines_are_seen(
    two_tenants: tuple[Seat, Seat],
) -> None:
    a, _ = two_tenants
    _load(a)
    [m] = _new_customer(a, TEXT)
    page = _card(a, m)
    for sent in ({}, {"seen-missed": "stale"}):
        refused = _discard_on_card(a, m, **sent)
        assert refused.status_code == 400
        shown = refused.content.decode()
        assert "남은 줄을 확인해 주세요." in shown and "석회 두포" in shown
    assert _states(a) == ["draft", "pending"]
    assert _discard_on_card(a, m, **{"seen-missed": _seen(page)}).status_code == 303
    assert _states(a) == ["discarded", "skipped"]


def test_discard_on_the_writes_screen_waits_until_the_lines_are_seen(
    two_tenants: tuple[Seat, Seat],
) -> None:
    a, _ = two_tenants
    _load(a)
    _new_customer(a, TEXT)
    asked = _asked(a)
    assert "석회 두포" in asked
    refused = _discard_on_writes(a)
    assert refused.status_code == 400 and "남은 줄을 확인해 주세요." in refused.content.decode()
    assert _states(a) == ["draft", "pending"]
    assert _discard_on_writes(a, **{"seen-missed": _seen(asked)}).status_code == 303
    assert _states(a) == ["discarded", "skipped"]


def test_every_paste_that_ends_is_shown_and_nothing_is_half_dropped(
    two_tenants: tuple[Seat, Seat],
) -> None:
    a, _ = two_tenants
    _load(a)
    first, _second = _new_customer(a, TEXT, TEXT.replace("석회", "비료"))
    asked = _asked(a)
    assert "석회 두포" in asked and "비료 두포" in asked
    only_first = _seen(_card(a, first))  # 거래처 칸도 둘을 함께 보인다
    assert only_first == _seen(asked)
    assert _discard_on_writes(a, **{"seen-missed": "stale"}).status_code == 400
    assert _states(a) == ["draft", "pending", "pending"]
    assert _discard_on_writes(a, **{"seen-missed": only_first}).status_code == 303
    assert _states(a) == ["discarded", "skipped", "skipped"]


def test_a_paste_with_another_open_case_is_not_asked(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    _load(a)
    other = "[선우길] [오전 9:05] 비료 두포"
    mine = _case(1, 1, party={"name": _quote(1, "들녘농원")})
    theirs = _case(2, 2, customer=_quote(2, "선우길", code="C007"))
    items = [
        _answer({"lines": [_line(1, "복합", "F01", "열포", 10)]}),
        _answer({"lines": [_line(2, "비료", "F02", "두포", 2)]}),
    ]
    fake = FakeProvider().script(_answer({"cases": [mine, theirs]}), *items)
    _post(a, fake, f"[들녘농원] [오전 9:00] 복합 열포\n{other}\n{LEFT}")
    for _ in range(3):
        _work(fake)
    one, _two = _messages(a)
    assert a.client.post(a.url(f"m/{one.pk}/customer/"), {"step": "new"}).status_code == 303
    assert 'name="seen-missed"' not in _asked(a)
    assert _discard_on_writes(a).status_code == 303
    assert _states(a) == ["discarded", "skipped", "pending"]
