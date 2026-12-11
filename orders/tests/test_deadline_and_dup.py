"""기한 말(「금요일까지」)이 품목 이름·줄 원문에 남지 않고(#273), 장부 중복은 빈 칸과
따로 나온다(#274). 화면이 타는 길(뷰 → 카드 HTML)로 본다."""

import re
from datetime import UTC, datetime

import pytest
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant

from accounts.testing import Seat
from intake import shell
from intake.models import Message
from orders import parser as P
from orders.tests import test_confirm_box as box

T0 = datetime(2026, 12, 12, 0, 0, tzinfo=UTC)
TEXT = (
    "안녕하세요 다라식품입니다. 금요일까지 품목 A 40개, 품목 B 12개 부탁드립니다. "
    "배송은 본점으로요. 감사합니다."
)


def test_위_글_그대로_품목_이름과_줄_원문에_기한_말이_없다() -> None:
    draft = P.parse(P.Reference(), TEXT, today="2026-12-12")
    assert [(x.item, x.raw) for x in draft.lines] == [
        ("품목 A", "품목 A 40개"),
        ("품목 B", "품목 B 12개 부탁드립니다"),
    ]
    assert "금요일까지" in draft.note  # 기한 말은 비고에만


@pytest.mark.parametrize(
    "due",
    ["월요일까지", "내일까지", "모레까지", "다음주 수요일까지", "이번주 금요일까지", "글피까지"],
)
def test_까지_꼴_기한_말은_품목_이름에서_빠진다(due: str) -> None:
    draft = P.parse(P.Reference(), f"{due} 품목 A 40개", today="2026-12-12")
    (line,) = draft.lines
    assert (line.item, line.raw) == ("품목 A", "품목 A 40개")


def test_화면_품목_줄에도_기한_말이_없다(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    with use_clock(FixedClock(T0)):
        assert a.client.post(a.url(), {"text": TEXT}).status_code == 303
    with with_tenant(a.tenant):
        (message,) = Message.objects.all()
        url = shell.case_url(message)
    html = a.client.get(url).content.decode()
    names = re.findall(r'name="code-\d+"[^>]*>\s*<option value="">([^<]*)</option>', html)
    raws = re.findall(r"원문 「([^」]*)」", html)
    assert names == ["품목 A · 단가표에 없음", "품목 B · 단가표에 없음"]
    assert raws and all("금요일" not in x for x in names + raws)


@pytest.mark.parametrize(
    ("due", "note"),
    [
        ("12월 20일까지", "12월 20일까지"),
        ("20일까지", "20일까지"),
        ("오후 3시까지", "오후 3시까지"),
        ("3시 전에", "3시 전에"),
    ],
)
def test_숫자_든_기한_말은_수량이_아니라_줄이_쪼개지지_않고_비고로_간다(
    due: str, note: str
) -> None:
    draft = P.parse(P.Reference(), f"{due} 품목 A 40개 부탁드립니다", today="2026-12-12")
    (line,) = draft.lines
    assert (line.item, line.raw, line.qty, line.unit) == (
        "품목 A",
        "품목 A 40개 부탁드립니다",
        40,
        "개",
    )
    assert note in draft.note


def test_화면에서도_숫자_든_기한_말로_줄이_쪼개지지_않는다(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    with use_clock(FixedClock(T0)):
        text = "12월 20일까지 품목 A 40개, 오후 3시까지 품목 B 12개 부탁드립니다."
        assert a.client.post(a.url(), {"text": text}).status_code == 303
    with with_tenant(a.tenant):
        (message,) = Message.objects.all()
        url = shell.case_url(message)
    html = a.client.get(url).content.decode()
    names = re.findall(r'name="code-\d+"[^>]*>\s*<option value="">([^<]*)</option>', html)
    qtys = re.findall(r'name="qty-\d+"[^>]*value="([^"]*)"', html)
    assert names == ["품목 A · 단가표에 없음", "품목 B · 단가표에 없음"] and qtys == ["40", "12"]
    assert all("까지" not in x for x in re.findall(r"원문 「([^」]*)」", html))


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
    miss: list[P.Missing] = [
        {"field": "customer", "msg": "거래처"},
        {"field": "line0.dup", "msg": "1줄"},
    ]
    assert str(P.MissingFields(miss)) == "빈 칸: 거래처 · 장부에 같은 주문: 1줄"
    assert str(P.MissingFields(miss[1:])) == "장부에 같은 주문: 1줄"
