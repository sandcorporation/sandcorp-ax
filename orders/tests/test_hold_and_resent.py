"""보류도 고친 값을 남긴다(#394). 같은 폼이 두 번 오면 둘째도 첫 결과를 받는다(#395)."""

from datetime import timedelta

import pytest
from sandcorp_kit.core.clock import FixedClock, now, use_clock
from sandcorp_kit.core.context import with_tenant

from accounts.testing import Seat, seat
from connector.models import Job
from intake.models import FlowDef, FlowSettings, Handoff, Message
from orders.tests.test_customers import (
    HEAD,
    PHONED,
    _card,
    _fresh,
    _load,
    _page,
    _paste,
    _screen,
    _state,
    _step,
)
from orders.tests.test_ledger_writes import NEW_ROW, _ready
from orders.tests.test_rejected_card import EDITS, LATE, _ledger, _values
from orders.tests.test_stale_card import STALE, _press

pytestmark = pytest.mark.usefixtures("recorded_drafts")

EDITED = ("77", "2026-04-20", "후문에 내려 주세요")


def _held_jobs(who: Seat) -> int:
    with with_tenant(who.tenant):
        return Handoff.objects.filter(to=Handoff.HELD).count()


def _jobs(who: Seat) -> int:
    with with_tenant(who.tenant):
        return Job.objects.count()


def _one(who: Seat) -> tuple[Message, dict[str, str]]:
    """거래처를 맞춘 주문 하나와 그 화면에서 수량·배송일·비고를 고친 폼."""
    (m,) = _paste(who, PHONED)
    assert _step(who, m, "same", candidate="C007", **_card(who, m)).status_code == 303
    return m, _card(who, m) | EDITS


# ── 보류 (#394) ──────────────────────────────────────────────────────────────────────────


def test_hold_keeps_the_edits(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    _load(a)
    m, form = _one(a)

    assert _press(a, m, form, "hold").status_code == 303

    assert (_state(a, m), _values(a, m)) == ("held", EDITED)
    assert 'value="77"' in _page(a, m)
    assert _held_jobs(a) == 1


def test_hold_on_an_order_already_held_says_the_edits_were_not_taken(
    two_tenants: tuple[Seat, Seat],
) -> None:
    a, _ = two_tenants
    _load(a)
    m, form = _one(a)
    other = seat(a.tenant.slug, email="second@example.test")
    assert _press(other, m, _card(other, m), "hold").status_code == 303
    before = _fresh(a, m).draft

    late = _press(a, m, form, "hold")

    assert late.status_code == 303 and f"?m={m.pk}" in late["Location"]
    page = a.client.get(late["Location"]).content.decode()
    assert "이미 보류한 건이라 고친 값은 들어가지 않았습니다" in page
    assert _fresh(a, m).draft == before and _held_jobs(a) == 1


def test_hold_from_a_stale_screen_is_not_taken(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    _load(a)
    m, form = _one(a)
    assert _press(a, m, _card(a, m), "add_line").status_code == 303
    before = _fresh(a, m).draft

    assert _press(a, m, form, "hold").status_code == 303

    assert (_state(a, m), _fresh(a, m).draft) == ("pending", before)
    assert STALE in _page(a, m)


def test_hold_keeps_the_edits_of_a_defined_flow(two_tenants: tuple[Seat, Seat]) -> None:
    """업무 정의 흐름: 고친 칸은 남고, 손대지 않은 AI 후보는 후보로 남는다."""
    a, _ = two_tenants
    fields = [
        {"id": "f1", "name": "요청한 곳", "type": "short", "values": []},
        {"id": "f2", "name": "견적 품목", "type": "short", "values": []},
    ]
    with with_tenant(a.tenant):
        FlowDef.objects.create(
            key="quotes", name="견적", source="paste", target="excel", fields=fields
        )
        FlowSettings.objects.create(flow="quotes", enabled=True, ai_enabled=False)
    assert a.client.post(a.url("w/quotes/"), {"text": "한빛상사: 호스"}).status_code == 303
    with with_tenant(a.tenant):
        m = Message.objects.get()
        m.ai = {"f2": "호스"}
        m.save(update_fields=["ai"])
    screen = _screen(a.client.get(a.url(f"w/quotes/?m={m.pk}")).content.decode())

    held = _press(a, m, screen | {"f1": "한빛상사", "f2": "호스"}, "hold")

    assert held.status_code == 303
    draft = _fresh(a, m).draft
    assert (draft["f1"], draft["f2"]) == ("한빛상사", "")


# ── 두 번 보낸 폼 (#395) ──────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("action", "said"),
    [("confirm", "확인했습니다"), ("hold", "보류해 넘길 일에 올렸습니다"), ("skip", "버렸습니다")],
)
def test_a_decision_sent_twice_reports_the_first_result(
    two_tenants: tuple[Seat, Seat], action: str, said: str
) -> None:
    a, _ = two_tenants
    _ready(a)
    m, form = _one(a)
    assert _press(a, m, form, action).status_code == 303
    after = (_state(a, m), _ledger(a), _held_jobs(a))

    assert _press(a, m, form, action).status_code == 303

    page = a.client.get(a.url("w/orders/")).content.decode()
    assert said in page and "들어가지 않았습니다" not in page
    assert (_state(a, m), _ledger(a), _held_jobs(a)) == after


def test_the_same_confirm_later_or_by_another_person_is_late(
    two_tenants: tuple[Seat, Seat],
) -> None:
    a, _ = two_tenants
    _load(a)
    m, form = _one(a)
    assert _press(a, m, form, "confirm").status_code == 303
    other = seat(a.tenant.slug, email="second@example.test")

    theirs = _press(other, m, form, "confirm")
    assert LATE in other.client.get(theirs["Location"]).content.decode()
    with use_clock(FixedClock(now() + timedelta(minutes=2))):
        mine = _press(a, m, form, "confirm")
    assert LATE in a.client.get(mine["Location"]).content.decode()


@pytest.mark.parametrize(
    ("step", "fields", "said"),
    [
        ("same", {"candidate": "C007"}, "맞춤 끝 · 선우길(C007)"),
        ("other", {"other": "C001"}, "맞춤 끝 · "),
        ("new", {}, "등록 초안을 만들었습니다"),
        ("discard", {}, "새 거래처와 묶인 주문을 버렸습니다"),
    ],
)
def test_a_customer_button_sent_twice_reports_the_first_result(
    two_tenants: tuple[Seat, Seat], step: str, fields: dict[str, str], said: str
) -> None:
    a, _ = two_tenants
    _load(a)
    (m,) = _paste(a, PHONED + "\n석회고토 3포")
    form = _card(a, m, 0) | {"qty-1": "77"} | fields
    assert _step(a, m, step, **form).status_code == 303
    after = (_state(a, m), _fresh(a, m).draft)

    assert _step(a, m, step, **form).status_code == 303

    page = a.client.get(a.url("w/orders/")).content.decode()
    assert said in page
    assert "이미" not in page and STALE not in page
    assert (_state(a, m), _fresh(a, m).draft) == after


def test_a_ledger_write_sent_twice_reports_the_first_result(
    two_tenants: tuple[Seat, Seat],
) -> None:
    a, _ = two_tenants
    _ready(a)
    (m,) = _paste(a, HEAD + "[들녘농원] [오전 9:00] 상토 10포")
    assert _step(a, m, "new").status_code == 303
    form = _card(a, m) | NEW_ROW
    assert _step(a, m, "write", **form).status_code == 303
    once = _jobs(a)

    assert _step(a, m, "write", **form).status_code == 303

    page = a.client.get(a.url("w/orders/")).content.decode()
    assert "코드 C100을 장부에 쓰는 중입니다" in page and "이미" not in page
    assert _jobs(a) == once
