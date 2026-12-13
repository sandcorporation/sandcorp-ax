"""건·넘길 일의 거래처 코드(명세 #239 6절)."""

from __future__ import annotations

from typing import Any

import pytest
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import with_tenant

from accounts.testing import Seat
from connector.models import ColumnMap
from intake import flows
from intake.models import FlowSettings, Handoff, Message
from orders import reference
from orders.models import Customer
from orders.tests.test_confirm_box import _form
from orders.tests.test_customers import HEAD, _confirm, _fresh, _load, _paste, _step

pytestmark = pytest.mark.usefixtures("recorded_drafts")

OTHER = {"kind": "other", "customer": "", "lines": "0", "delivery_date": "", "note": ""}


def _order(sender: str, body: str = "상토 3포") -> str:
    return f"{HEAD}[{sender}] [오전 9:30] {body}"


def _hold(who: Seat, m: Message) -> None:
    assert who.client.post(who.url(f"m/{m.pk}/"), {"action": "hold"}).status_code == 303


def _handoffs(who: Seat, m: Message) -> dict[str, str]:
    """그 건의 넘길 일: 넘길 곳 → 거래처 코드."""
    with with_tenant(who.tenant):
        return dict(Handoff.objects.filter(message=m).values_list("to", "customer_code"))


def _other(who: Seat, m: Message, **extra: str) -> None:
    """「주문 아님」으로 확인 — 화면처럼 초안의 판을 함께 보낸다."""
    with with_tenant(who.tenant):
        m.refresh_from_db()
        data = OTHER | {"draft-version": flows.version(m)} | extra
    assert who.client.post(who.url(f"m/{m.pk}/"), data).status_code == 303


def _customers(who: Seat, *rows: tuple[str, str]) -> None:
    with with_tenant(who.tenant):
        reference.replace({"customers": [{"code": c, "name": n} for c, n in rows]})


def test_known_customer_code_goes_to_the_message_and_its_handoffs(
    two_tenants: tuple[Seat, Seat],
) -> None:
    a, _ = two_tenants
    _load(a)
    (m,) = _paste(a, _order("선우길", "계산서 좀 보내줘요"))
    assert m.customer_code == "C007"  # 만들 때
    _hold(a, m)
    assert _handoffs(a, m) == {"보류": "C007"}
    _other(a, m, customer="C007")
    assert _fresh(a, m).customer_code == "C007"
    assert _handoffs(a, m) == {"보류": "C007", "경리": "C007"}


def test_editing_the_card_and_confirming_save_the_picked_code(
    two_tenants: tuple[Seat, Seat],
) -> None:
    a, _ = two_tenants
    _load(a)
    (m,) = _paste(a)  # 모르는 거래처
    assert m.customer_code == ""
    form = _form(m, customer="C007", action="add_line")
    assert a.client.post(a.url(f"m/{m.pk}/"), form).status_code == 303
    assert _fresh(a, m).customer_code == "C007"

    _other(a, m, customer="C001")
    assert _fresh(a, m).customer_code == "C001"
    assert _handoffs(a, m) == {"접수 확인": "C001"}


def _unmatched(who: Seat, *senders: str) -> list[Message]:
    """사본이 비었을 때 받아 건에 거래처 코드가 없다."""
    with with_tenant(who.tenant):
        FlowSettings.objects.get_or_create(flow="orders", defaults={"ai_enabled": False})
    for sender in senders:
        _paste(who, _order(sender, "계산서 좀 보내줘요"))
    with with_tenant(who.tenant):
        found = {m.draft["sender"]: m for m in Message.objects.all()}
    return [found[s] for s in senders]


def test_handoff_without_a_code_takes_the_only_customer_of_that_name(
    two_tenants: tuple[Seat, Seat],
) -> None:
    a, _ = two_tenants
    held = _unmatched(a, "박농원", "김철수", "없는이")
    confirmed = _unmatched(a, "편옥자", "이영희", "또없는이")
    _customers(
        a,
        ("C1", "박농원"),
        ("C2", "김철수"),
        ("C3", "김철수"),
        ("C4", "편옥자"),
        ("C5", "이영희"),
        ("C6", "이영희"),
    )
    for m in held:
        _hold(a, m)
    assert [_handoffs(a, m)["보류"] for m in held] == ["C1", "", ""]
    for m in confirmed:
        _other(a, m)
    assert [_handoffs(a, m)["경리"] for m in confirmed] == ["C4", "", ""]
    assert [_fresh(a, m).customer_code for m in [*held, *confirmed]] == [""] * 6


def test_held_handoff_matches_the_sender_not_the_candidate_in_its_title(
    two_tenants: tuple[Seat, Seat],
) -> None:
    a, _ = two_tenants
    (m,) = _unmatched(a, "박농")
    _customers(a, ("C1", "박농원"), ("C2", "박농장"))
    with with_tenant(a.tenant):
        picked: dict[str, Any] = {**m.draft["customer"], "candidates": ["C1", "C2"]}
        Message.objects.filter(pk=m.pk).update(draft={**m.draft, "customer": picked})
    _hold(a, m)
    with with_tenant(a.tenant):
        handoff = Handoff.objects.get(message=m)
    assert (handoff.customer, handoff.customer_code) == ("박농원", "")


def test_release_fills_the_message_and_its_blank_handoffs(
    two_tenants: tuple[Seat, Seat],
) -> None:
    a, _ = two_tenants
    _load(a)
    _paste(a)
    first, second = _paste(a, _order("들녘농원", "상토 5포랑 무슨 약 써야 해요"))  # 상담도
    _hold(a, first)
    assert _step(a, second, "new").status_code == 303
    with with_tenant(a.tenant):  # 같은 이름의 거래처가 있어도 새 거래처의 넘길 일은 잇지 않는다
        Customer.objects.create(code="C900", name="들녘농원")
    assert _confirm(a, second).status_code == 303
    assert _handoffs(a, first) == {"보류": ""}
    assert _handoffs(a, second) == {"상담팀": ""}

    assert _step(a, first, "sameas", same_code="C007").status_code == 303
    assert [_fresh(a, m).customer_code for m in (first, second)] == ["C007", "C007"]
    assert _handoffs(a, first) == {"보류": "C007"}
    assert _handoffs(a, second) == {"상담팀": "C007"}


def test_long_role_values_are_cut_to_the_handoff_columns(
    two_tenants: tuple[Seat, Seat],
) -> None:
    a, _ = two_tenants
    _load(a)
    long = "가" * 120
    with with_tenant(a.tenant):
        for column, name, role in (
            ("C", "마을", ColumnMap.Role.TWIN),
            ("D", "담당영업", ColumnMap.Role.OWNER),
        ):
            ColumnMap.objects.create(
                kind="customers",
                column=column,
                model_field=f"extra:{name}",
                role=role,
                source=ColumnMap.Source.ADMIN,
                confirmed_at=now(),
            )
        Customer.objects.filter(code="C007").update(extra={"마을": long, "담당영업": long})
    (m,) = _paste(a, _order("선우길", "단가 좀 알려줘요"))
    _other(a, m, customer="C007")
    with with_tenant(a.tenant):
        found = Handoff.objects.get(message=m, to__startswith="담당영업")
    assert found.to == f"담당영업({long})"[:32]
    assert found.customer == f"선우길 · {long}"[:100]
    assert found.customer_code == "C007"
