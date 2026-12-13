"""변경 초안의 「기존 주문」 고르기 칸은 확인을 실패하기 전부터 있다(#28)."""

import re
from datetime import timedelta
from decimal import Decimal

import pytest
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant

from accounts.testing import Seat
from intake.models import Message
from orders.models import OrderLine
from orders.tests.test_confirm_box import T0, _form, _load, _messages

pytestmark = pytest.mark.usefixtures("recorded_drafts")

DAY = "--------------- 2026년 4월 14일 화요일 ---------------\n"


def _confirmed_order(a: Seat) -> str:
    _load(a)
    with use_clock(FixedClock(T0)):
        a.client.post(a.url(), {"text": DAY + "[선우길] [오전 5:50] 상토 삼십포"})
        (m,) = _messages(a)
        assert a.client.post(a.url(f"m/{m.id}/"), _form(m)).status_code == 303
    with with_tenant(a.tenant):
        return OrderLine.objects.get().ref


def _open(a: Seat, text: str) -> Message:
    with use_clock(FixedClock(T0 + timedelta(minutes=5))):
        a.client.post(a.url(), {"text": DAY + text})
    with with_tenant(a.tenant):
        return Message.objects.get(state="pending")


def _picker(body: str, m: Message) -> str:
    found = re.search(rf'<fieldset id="{m.id}-links".*?</fieldset>', body, re.S)
    assert found, "기존 주문 칸이 없다"
    return found.group(0)


def test_change_draft_shows_picker_on_first_view(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    ref = _confirmed_order(a)
    m = _open(a, "[선우길] [오전 6:10] 상토 사십포로 바꿔줘요")
    assert m.draft["kind"] == "change"
    picker = _picker(a.client.get(a.url()).content.decode(), m)
    assert "hidden" not in picker.split(">", 1)[0]
    assert f'value="{ref}" checked' in picker


def test_order_draft_has_picker_ready_for_switch_to_change(
    two_tenants: tuple[Seat, Seat],
) -> None:
    a, _ = two_tenants
    ref = _confirmed_order(a)
    m = _open(a, "[선우길] [오전 6:10] 상토 사십포")
    assert m.draft["kind"] == "order"
    picker = _picker(a.client.get(a.url()).content.decode(), m)
    assert " hidden disabled" in picker.split(">", 1)[0]
    assert f'value="{ref}"' in picker

    form = _form(m, kind="change") | {"link": [ref]}
    with use_clock(FixedClock(T0 + timedelta(minutes=6))):
        assert a.client.post(a.url(f"m/{m.id}/"), form).status_code == 303
    with with_tenant(a.tenant):
        line = OrderLine.objects.get()
    assert (line.ref, line.qty) == (ref, Decimal(40))


def test_links_of_every_customer_wait_for_customer_pick(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    ref = _confirmed_order(a)
    m = _open(a, "상토 사십포로 바꿔줘요")  # 보낸 사람 없음 — 거래처가 비었다
    assert m.draft["kind"] == "change" and m.draft["customer"]["code"] is None
    picker = _picker(a.client.get(a.url()).content.decode(), m)
    link = re.search(
        rf'<label[^>]*data-customer="(\w+)"[^>]*>(<input[^>]*value="{ref}"[^>]*>)', picker
    )
    assert link, "다른 거래처의 미출고 주문이 칸에 실려 있어야 거래처를 고르면 바로 보인다"
    assert " hidden" in link.group(0).split(">", 1)[0] and "disabled" in link.group(2)
    assert "연결할 미출고 주문이 없음" in picker

    with with_tenant(a.tenant):
        m.ai = {"customer": [link.group(1)]}  # 처음 그려질 때 거래처 후보가 있으면
        m.save(update_fields=["ai"])
    picker = _picker(a.client.get(a.url()).content.decode(), m)
    shown = re.search(
        rf'<label[^>]*data-customer="\w+"[^>]*><input[^>]*value="{ref}"[^>]*>', picker
    )
    assert shown and " hidden" not in shown.group(0) and "disabled" not in shown.group(0)
    assert "후보 1건" in picker
