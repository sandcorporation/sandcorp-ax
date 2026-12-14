"""확인할 건 후보·경고: 장부 = 엑셀 사본 + 안 쓰인 확인 주문. 넘길 일·단가 확인, 배송 문의 정보."""

import json
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant

from accounts.testing import Seat, assert_closed, assert_isolated
from connector import snapshots
from connector.testing import bind_all
from intake import flows
from intake.models import Message
from orders import reference, services, wordmap

pytestmark = pytest.mark.usefixtures("recorded_drafts")

DATA = Path(__file__).parent / "data" / "reference.json"
T0 = datetime(2026, 4, 14, 0, 0, tzinfo=UTC)
DAY = "--------------- 2026년 4월 14일 화요일 ---------------\n"
SHEET_ROW = {
    "received_at": "2026-04-13",
    "at": "2026-04-13 08:00",
    "by": "엑셀",
    "source": "전화",
    "customer_code": "C001",
    "customer_name": "박말순",
    "code": "F03",
    "qty": "4",
    "unit": "포",
    "price": None,
    "delivery_date": "2026-04-15",
    "seq": "오전",
}


def _load(seat: Seat) -> None:
    bind_all(seat.tenant, "orders")
    with with_tenant(seat.tenant):
        reference.replace(json.loads(DATA.read_text()))


def _sheet(seat: Seat, *rows: tuple[str, Mapping[str, object]]) -> None:
    raw = [{"row": n, "id": key, "values": v} for n, (key, v) in enumerate(rows, start=2)]
    with with_tenant(seat.tenant), use_clock(FixedClock(T0)):
        snapshots.receive("orders", "h", raw)


def _paste(seat: Seat, line: str, at: timedelta = timedelta()) -> Message:
    with use_clock(FixedClock(T0 + at)):
        assert seat.client.post(seat.url(), {"text": DAY + line}).status_code == 303
    with with_tenant(seat.tenant):
        return Message.objects.order_by("-paste__pasted_at", "-position").first()  # type: ignore[return-value]


def _confirm(seat: Seat, m: Message, at: timedelta, **extra: str) -> int:
    d = m.draft
    form = {
        "kind": d["kind"],
        "customer": d["customer"]["code"] or "",
        "lines": str(len(d["lines"])),
        "delivery_date": d["delivery_date"],
        "note": d["note"],
        "link": d["selected_links"],
    }
    for i, line in enumerate(d["lines"]):
        form |= {f"code-{i}": line["code"] or "", f"qty-{i}": str(line["qty"] or "")}
        form |= {f"unit-{i}": line["unit"] or ""}
    with with_tenant(seat.tenant):
        form["draft-version"] = flows.version(m)
    form |= extra
    with use_clock(FixedClock(T0 + at)):
        return int(seat.client.post(seat.url(f"m/{m.id}/"), form).status_code)


def test_ledger_is_sheet_plus_unwritten_confirmed(two_tenants: tuple[Seat, Seat]) -> None:
    a, b = two_tenants
    _load(a)
    _sheet(a, ("XL1", SHEET_ROW), ("", SHEET_ROW | {"code": "F04"}))  # id 없는 손 줄은 빼고
    first = _paste(a, "[박말순] [오전 7:00] 석회고토 다섯포")
    assert _confirm(a, first, timedelta(seconds=30)) == 303
    with with_tenant(a.tenant):
        rows = services.ledger_rows()
    assert (rows[0].id, rows[0].code) == ("XL1", "F03")
    assert [r.code for r in rows] == ["F03", "F04"]  # 확인 주문(아직 안 쓰임)도 장부에

    past = _paste(a, "[박말순] [오전 9:00] 저번거랑 같은거 열포", timedelta(minutes=1))
    assert past.draft["ref_past"]
    # 직전 주문: 아직 안 쓰인 확인 주문(F04)이 먼저, 그다음 사본(F03)
    assert [o["code"] for o in past.draft["past_orders"]] == ["F04", "F03"]

    again = _paste(a, "[박말순] [오전 9:05] 석회고토 다섯포", timedelta(minutes=2))
    page = a.client.get(a.url()).content.decode()
    assert "장부에 같은 주문" in page and "입력 owner@alpha.example.test" in page
    assert _confirm(a, again, timedelta(minutes=3)) == 400
    with with_tenant(b.tenant):
        assert services.ledger_rows() == []


def _old(seat: Seat, m: Message, **parts: object) -> Message:
    """옛 읽기가 저장한 초안 꼴(`questions` 칸 없음)."""
    with with_tenant(seat.tenant):
        m.draft = {k: v for k, v in m.draft.items() if k != "questions"} | parts
        m.save(update_fields=["draft"])
    return m


def test_old_draft_units_are_learned_and_recalled_per_tenant(
    two_tenants: tuple[Seat, Seat],
) -> None:
    a, b = two_tenants
    _load(a)
    _load(b)
    m = _old(a, _paste(a, "[박말순] [오전 7:00] 석회고토 두박스"))
    customer, line = m.draft["customer"], m.draft["lines"][0]
    said = (customer["code"], line["code"], line["unit_raw"])
    assert _confirm(a, m, timedelta(seconds=30), **{"qty-0": "20", "unit-0": "포"}) == 303
    with with_tenant(a.tenant):
        assert wordmap.own_unit(*said) == ("포", 10)
    with with_tenant(b.tenant):
        assert wordmap.own_unit(*said) is None
    # 거래처를 못 정한 옛 초안에서 거래처를 고르면 정한 환산이 걸린다
    again = _paste(a, "[박말순] [오전 9:00] 석회고토 세박스", timedelta(minutes=1))
    again = _old(a, again, customer=customer | {"code": None})
    picked = {"customer": customer["code"], "qty-0": "30", "unit-0": "포"}
    assert _confirm(a, again, timedelta(minutes=2), **picked) == 303
    with with_tenant(a.tenant):
        again.refresh_from_db()
    assert again.draft["lines"][0]["conversion"] == "3박스 → 30포 (이전에 정함)"


def test_handoffs_prices_and_inquiry_answers(two_tenants: tuple[Seat, Seat]) -> None:
    a, b = two_tenants
    _load(a)
    _sheet(a, ("XL1", SHEET_ROW))
    bill = _paste(a, "[편옥자] [오전 8:10] 계산서 좀 보내줘요")
    assert _confirm(a, bill, timedelta(seconds=10)) == 303

    handoffs = a.client.get(a.url("handoffs/")).content.decode()
    assert "경리" in handoffs and "계산서 좀 보내줘요" in handoffs
    assert 'aria-current="page">넘길 일' in handoffs
    prices = a.client.get(a.url("prices/")).content.decode()
    assert "흙살이 가축분퇴비" in prices and "입력 엑셀" in prices

    _paste(a, "[박말순] [오전 9:00] 퇴비 아직 안 왔어요", timedelta(minutes=1))
    page = a.client.get(a.url()).content.decode()
    assert 'aria-label="답할 정보"' in page
    assert "<dt>배송일</dt><dd>4/15</dd><dt>회차</dt><dd>오전</dd>" in page

    assert_isolated(b, ["handoffs/", "prices/"], ["계산서 좀", "흙살이"])
    assert_closed(b, a, ["handoffs/", "prices/"])
