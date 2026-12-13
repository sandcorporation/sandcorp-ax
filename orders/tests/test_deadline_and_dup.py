"""장부 중복은 빈 칸과 따로 나온다(#274). 화면이 타는 길(뷰 → 카드 HTML)로 본다."""

import re
from datetime import UTC, datetime

import pytest

from accounts.testing import Seat
from orders import confirming
from orders.tests import test_confirm_box as box

pytestmark = pytest.mark.usefixtures("recorded_drafts")

T0 = datetime(2026, 12, 12, 0, 0, tzinfo=UTC)


def _fail(a: Seat, text: str, **extra: str) -> str:
    box._load(a)
    a.client.post(a.url(), {"text": f"[방순임] [오전 9:00] {text}"})
    (m,) = box._messages(a)
    ok = a.client.post(a.url(f"m/{m.id}/"), box._form(m))
    assert ok.status_code == 303
    a.client.post(a.url(), {"text": f"[방순임] [오전 9:05] {text}"})
    again = box._messages(a)[-1]
    return a.client.post(a.url(f"m/{again.id}/"), box._form(again, **extra)).content.decode()


def _alert(html: str) -> str:
    found = re.search(r'id="save-e".*?</span></div>', html, re.S)
    assert found
    return re.sub(r"\s+", " ", found[0])


def test_장부_중복만이면_빈_칸_머리말이_없다(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    alert = _alert(_fail(a, "복합비료 7포"))
    assert "장부에 같은 주문: 1줄" in alert and "빈 칸" not in alert


def test_빈_칸만이면_장부_중복_말이_없다(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    box._load(a)
    a.client.post(a.url(), {"text": "점적 4롤"})
    (m,) = box._messages(a)
    alert = _alert(a.client.post(a.url(f"m/{m.id}/"), box._form(m)).content.decode())
    assert "빈 칸: 거래처" in alert and "장부에 같은 주문" not in alert


def test_빈_칸과_장부_중복이_둘_다면_따로_나온다(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    alert = _alert(_fail(a, "복합비료 7포", delivery_date=""))
    assert "빈 칸: 배송일 장부에 같은 주문: 1줄" in alert


def test_확인_예외_글도_까닭을_나눈다() -> None:
    miss: list[confirming.Missing] = [
        {"field": "customer", "msg": "거래처"},
        {"field": "line0.dup", "msg": "1줄"},
    ]
    assert str(confirming.MissingFields(miss)) == "빈 칸: 거래처 · 장부에 같은 주문: 1줄"
    assert str(confirming.MissingFields(miss[1:])) == "장부에 같은 주문: 1줄"
