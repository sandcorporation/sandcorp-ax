"""초안의 품목 줄 더하기·빼기(#32)."""

import pytest
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant

from accounts.testing import Seat
from intake.models import Message
from orders.models import OrderLine
from orders.tests.test_confirm_box import T0, _form, _load, _messages

pytestmark = pytest.mark.usefixtures("recorded_drafts")

DAY = "--------------- 2026년 4월 14일 화요일 ---------------\n"


def _one(a: Seat, text: str) -> Message:
    _load(a)
    with use_clock(FixedClock(T0)):
        a.client.post(a.url(), {"text": DAY + text})
    (m,) = _messages(a)
    return m


def _codes(a: Seat) -> list[tuple[str, int]]:
    with with_tenant(a.tenant):
        return [(x.code, int(x.qty)) for x in OrderLine.objects.order_by("code")]


def test_add_a_line_then_confirm_both(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    m = _one(a, "[선우길] [오전 5:50] 상토 삼십포")
    first = m.draft["lines"][0]["code"]
    form = _form(m, action="add_line", **{"qty-0": "25"})
    with use_clock(FixedClock(T0)):
        assert a.client.post(a.url(f"m/{m.id}/"), form).status_code == 303
    m.refresh_from_db()
    assert [(x["code"], x["qty"]) for x in m.draft["lines"]] == [(first, 25), (None, None)]
    assert m.state == "pending"
    page = a.client.get(a.url()).content.decode()
    assert 'aria-label="품목 2"' in page and "1줄 빼기" in page

    form = _form(m, **{"code-1": "F04", "qty-1": "3", "unit-1": "포"})
    with use_clock(FixedClock(T0)):
        assert a.client.post(a.url(f"m/{m.id}/"), form).status_code == 303
    assert _codes(a) == sorted([(first, 25), ("F04", 3)])


def test_drop_a_misread_line_on_confirm(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    m = _one(a, "[선우길] [오전 5:50] 상토 삼십포")
    first = m.draft["lines"][0]["code"]
    with use_clock(FixedClock(T0)):
        a.client.post(a.url(f"m/{m.id}/"), _form(m, action="add_line"))
    m.refresh_from_db()
    page = a.client.get(a.url()).content.decode()
    assert 'name="drop-1"' in page

    form = _form(m, **{"drop-0": "1", "code-1": "F04", "qty-1": "3", "unit-1": "포"})
    with use_clock(FixedClock(T0)):
        assert a.client.post(a.url(f"m/{m.id}/"), form).status_code == 303
    assert _codes(a) == [("F04", 3)]
    assert first != "F04"


def test_last_line_cannot_be_dropped(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    m = _one(a, "[선우길] [오전 5:50] 상토 삼십포")
    assert 'name="drop-0"' not in a.client.get(a.url()).content.decode()
    with use_clock(FixedClock(T0)):
        r = a.client.post(a.url(f"m/{m.id}/"), _form(m, **{"drop-0": "1"}))
    assert r.status_code == 400 and "품목 줄" in r.content.decode()
    assert _codes(a) == []


def test_ai_hints_follow_lines_after_drop_and_add(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    m = _one(a, "[선우길] [오전 5:50] 상토 삼십포")
    with use_clock(FixedClock(T0)):
        a.client.post(a.url(f"m/{m.id}/"), _form(m, action="add_line"))
    m.refresh_from_db()
    with with_tenant(a.tenant):
        m.ai = {"customer": ["C001"], "lines": {"0": {"qty": 5}, "1": {"code": "F04"}}}
        m.save(update_fields=["ai"])

    with use_clock(FixedClock(T0)):
        a.client.post(a.url(f"m/{m.id}/"), _form(m, action="add_line", **{"drop-0": "1"}))
    m.refresh_from_db()
    assert len(m.draft["lines"]) == 2
    assert m.ai == {"customer": ["C001"], "lines": {"0": {"code": "F04"}}}  # 새 줄 1 은 빈 후보
