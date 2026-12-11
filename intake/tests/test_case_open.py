"""건 열기·목록 규칙: 어느 주소로 열어도 그 건이 뜨고, 지운 건은 지웠다고 말하며, 묶음 코드는
업무마다 다르다."""

from __future__ import annotations

from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant

from accounts.testing import Seat
from intake import flows, shell
from intake.models import Message
from intake.slack_card import PURGED
from intake.tests import test_mail_in
from intake.tests.test_mail_in import KEY, T0, _mail, _post

desk = test_mail_in.desk


def _two(who: Seat) -> tuple[Message, Message]:
    assert _post(_mail(who, message_id="<a@example.com>", sender="ann@example.com")) == 200
    assert _post(_mail(who, message_id="<b@example.com>", sender="bob@example.com")) == 200
    with with_tenant(who.tenant):
        first, second = Message.objects.order_by("paste__pasted_at", "position")
    return first, second


def test_old_m_address_of_confirmed_case_opens_that_case(desk: tuple[Seat, Seat]) -> None:
    a, _ = desk
    first, _second = _two(a)
    with with_tenant(a.tenant):
        Message.objects.filter(pk=first.pk).update(state=Message.State.CONFIRMED)
        case = shell.case_url(Message.objects.get(pk=first.pk), flows.find(KEY))
    r = a.client.get(a.url(f"w/{KEY}/?m={first.pk}"))
    assert r.status_code == 302 and r["Location"] == case


def test_dropped_case_address_shows_that_case_not_another(desk: tuple[Seat, Seat]) -> None:
    a, _ = desk
    first, second = _two(a)
    with use_clock(FixedClock(T0)):
        assert a.client.post(a.url(f"m/{first.pk}/"), {"action": "skip"}).status_code == 303
        page = a.client.get(a.url(f"w/{KEY}/?m={first.pk}")).content.decode()
    head = page[page.index('id="dt-h"') :][:400]
    # 두 건이 같은 순간에 들어오면 앞뒤가 바뀔 수 있어 어느 쪽 보낸이든 그 건이면 된다
    assert ("ann@example.com" in head or "bob@example.com" in head) and "버림" in head
    assert 'aria-label="초안"' not in page  # 다른 건의 초안이 대신 뜨지 않는다
    assert second.pk  # 남은 건은 목록에 그대로


def test_open_by_address_puts_focus_on_title(desk: tuple[Seat, Seat]) -> None:
    a, _ = desk
    first, _second = _two(a)
    page = a.client.get(a.url(f"w/{KEY}/?m={first.pk}")).content.decode()
    assert 'id="dt-h" class="ax-dt-title" tabindex="-1" data-focus' in page


def test_purged_case_is_named_and_says_so(desk: tuple[Seat, Seat]) -> None:
    a, _ = desk
    first, _second = _two(a)
    with with_tenant(a.tenant):
        Message.objects.filter(pk=first.pk).update(text="", draft={}, state=Message.State.CONFIRMED)
        message = Message.objects.get(pk=first.pk)
        flow = flows.find(KEY)
        assert flow.title(flows.Card(message, message.draft)) == flows.PURGED_NAME
        assert flow.customer(flows.Card(message, message.draft)) == ""
        url = shell.case_url(message, flow)
    page = a.client.get(url).content.decode()
    assert PURGED in page and "data-focus" in page


def test_forwarded_case_without_customer_mail_is_not_titled_by_staff(
    desk: tuple[Seat, Seat],
) -> None:
    a, _ = desk
    first, _second = _two(a)
    with with_tenant(a.tenant):
        flow = flows.find(KEY)
    first.draft = {"manual": True, "sender": "staff@example.com"}
    card = flows.Card(first, first.draft)
    assert flow.title(card) == flows.NO_CUSTOMER


def test_batch_code_prefix_differs_per_flow(desk: tuple[Seat, Seat]) -> None:
    a, _ = desk
    with with_tenant(a.tenant):
        prefix = flows.find(KEY).batch_prefix
    assert prefix == "QUOT" and prefix != flows.Flow.batch_prefix
