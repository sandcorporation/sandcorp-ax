"""확인할 건: 묶음 → 건별 초안 → 확인(원장 시각) → 건당 확인 시간, 테넌트 격리."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant

from accounts.testing import Seat, assert_closed, assert_isolated
from intake import services as intake_services
from intake.models import LedgerEntry, Message
from orders import reference
from orders.models import OrderLine
from orders.parser import Row

DATA = Path(__file__).parent / "data" / "reference.json"
T0 = datetime(2026, 4, 14, 0, 0, tzinfo=UTC)
BATCH = (
    "--------------- 2026년 4월 14일 화요일 ---------------\n"
    "[선우길] [오전 5:50] 상토 삼십포\n"
    "[반영순] [오전 7:02] 진딧물약 세병 오늘 꼭\n"
    "[편옥자] [오전 8:10] 계산서 좀 보내줘요"
)
SCREENS = ["", "api/messages"]


def _load(seat: Seat) -> None:
    with with_tenant(seat.tenant):
        reference.replace(json.loads(DATA.read_text()))


def _messages(seat: Seat) -> list[Message]:
    with with_tenant(seat.tenant):
        return list(Message.objects.order_by("paste__pasted_at", "position"))


def _form(m: Message, **extra: str) -> dict[str, str | list[str]]:
    """화면이 미리 채워 보내는 값 그대로."""
    d = m.draft
    data: dict[str, str | list[str]] = {
        "kind": d["kind"],
        "customer": d["customer"]["code"] or "",
        "lines": str(len(d["lines"])),
        "delivery_date": d["delivery_date"],
        "note": d["note"],
        "link": d["selected_links"],
    }
    for i, line in enumerate(d["lines"]):
        data[f"code-{i}"] = line["code"] or ""
        data[f"qty-{i}"] = "" if line["qty"] is None else str(line["qty"])
        data[f"unit-{i}"] = line["unit"] or ""
    data.update(extra)
    return data


def test_batch_is_split_confirmed_and_timed(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    _load(a)
    with use_clock(FixedClock(T0)):
        assert a.client.post(a.url(), {"text": BATCH}).status_code == 303
    first, second, third = _messages(a)
    assert [m.draft["sender"] for m in (first, second, third)] == ["선우길", "반영순", "편옥자"]
    assert first.draft["lines"][0]["code"] == "M05"

    page = a.client.get(a.url()).content.decode()
    assert page.count('class="ax-row"') == 3 and "상토 삼십포" in page
    assert 'aria-label="1번 선우길, 원예용 상토 30포"' in page  # 낭독기도 요약(품목)을 읽는다

    with use_clock(FixedClock(T0 + timedelta(seconds=20))):
        assert a.client.post(a.url(f"m/{first.id}/"), _form(first)).status_code == 303
    with use_clock(FixedClock(T0 + timedelta(seconds=45))):
        assert a.client.post(a.url(f"m/{second.id}/"), _form(second)).status_code == 303
    with use_clock(FixedClock(T0 + timedelta(seconds=60))):
        r = a.client.post(a.url(f"m/{third.id}/"), _form(third, action="skip"))
        assert r.status_code == 303

    with with_tenant(a.tenant):
        entries = list(LedgerEntry.objects.values_list("action", "at"))
        assert entries == [
            ("pasted", T0),
            ("confirmed", T0 + timedelta(seconds=20)),
            ("confirmed", T0 + timedelta(seconds=45)),
            ("skipped", T0 + timedelta(seconds=60)),
        ]
        lines = list(OrderLine.objects.values_list("customer_code", "code", "qty", "unit"))
        assert sorted((c, p, int(q), u) for c, p, q, u in lines) == [
            ("C007", "M05", 30, "포"),
            ("C010", "P02", 3, "병"),
        ]
        assert all(len(x.id) == 26 for x in OrderLine.objects.all())
        paste = first.paste
        # 버린 건은 빼고 확인한 두 건으로: 45초 ÷ 2
        assert intake_services.seconds_per_message(paste) == 22.5
        assert intake_services.median_seconds_per_message() == 22.5
    assert "22초" in a.client.get(a.url()).content.decode()


def test_hold_drop_restore_by_batch(two_tenants: tuple[Seat, Seat]) -> None:
    a, b = two_tenants
    _load(a)
    with use_clock(FixedClock(T0)):
        a.client.post(a.url(), {"text": BATCH})
    first, second, third = _messages(a)
    with use_clock(FixedClock(T0 + timedelta(seconds=10))):
        assert a.client.post(a.url(f"m/{first.id}/"), {"action": "hold"}).status_code == 303
        assert a.client.post(a.url(f"m/{third.id}/"), {"action": "skip"}).status_code == 303
    page = a.client.get(a.url()).content.decode()
    assert page.count('class="ax-row"') == 2  # 보류는 남고 버린 건은 빠진다
    assert ">09:00</span> 붙여넣음" in page  # 묶음 머리: 붙여넣은 시각(Asia/Seoul)
    assert "버림 1" in page and "편옥자 되살리기" in page
    assert ">보류<" in page

    with use_clock(FixedClock(T0 + timedelta(seconds=30))):
        assert a.client.post(a.url(f"m/{third.id}/"), {"action": "restore"}).status_code == 303
        a.client.post(a.url(f"m/{third.id}/"), {"action": "skip"})
    with use_clock(FixedClock(T0 + timedelta(seconds=40))):
        assert a.client.post(a.url(f"m/{second.id}/"), _form(second)).status_code == 303
    with with_tenant(a.tenant):
        assert intake_services.seconds_per_message(first.paste) is None  # 보류가 남아 있다
    with use_clock(FixedClock(T0 + timedelta(seconds=100))):
        assert a.client.post(a.url(f"m/{first.id}/"), _form(first)).status_code == 303
    with with_tenant(a.tenant):
        assert [m.state for m in _messages(a)] == ["confirmed", "confirmed", "skipped"]
        # 보류 건은 확인된 시점(100초)에 센다, 버린 건은 뺀다: 100 ÷ 2
        assert intake_services.seconds_per_message(first.paste) == 50.0
        actions = list(LedgerEntry.objects.values_list("action", flat=True))
        assert actions.count("restored") == 1 and actions.count("held") == 1
    assert b.client.post(a.url(f"m/{third.id}/"), {"action": "restore"}).status_code == 403
    assert b.client.post(b.url(f"m/{third.id}/"), {"action": "restore"}).status_code == 404


def test_missing_fields_keep_it_pending(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    _load(a)
    a.client.post(a.url(), {"text": "점적 4롤"})  # 보낸 사람 없음 → 거래처 빈 칸
    (m,) = _messages(a)
    r = a.client.post(a.url(f"m/{m.id}/"), _form(m))
    assert r.status_code == 400
    assert "빈 칸: 거래처" in r.content.decode()
    with with_tenant(a.tenant):
        assert Message.objects.get().state == "pending"
        assert not OrderLine.objects.exists()
    r = a.client.post(a.url(f"m/{m.id}/"), _form(m, customer="C012"))
    assert r.status_code == 303
    a.client.post(a.url(f"m/{m.id}/"), _form(m, customer="C012"))  # 두 번 눌러도 줄 하나
    with with_tenant(a.tenant):
        assert OrderLine.objects.count() == 1
        assert LedgerEntry.objects.filter(action="confirmed").count() == 1


def test_confirmed_order_is_duplicate_for_same_text(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    _load(a)
    a.client.post(a.url(), {"text": "[방순임] [오전 9:00] 복합비료 7포"})
    (m,) = _messages(a)
    a.client.post(a.url(f"m/{m.id}/"), _form(m))
    a.client.post(a.url(), {"text": "[방순임] [오전 9:05] 복합비료 7포"})
    again = _messages(a)[-1]
    r = a.client.post(a.url(f"m/{again.id}/"), _form(again))
    assert r.status_code == 400
    assert "장부에 같은 주문: 1줄" in r.content.decode()


def test_tenant_a_messages_are_invisible_to_b(two_tenants: tuple[Seat, Seat]) -> None:
    a, b = two_tenants
    _load(a)
    a.client.post(a.url(), {"text": "[선우길] [오전 5:50] 알파만의 상토 삼십포"})
    (m,) = _messages(a)
    assert_isolated(b, SCREENS, ["알파만의"])
    assert_closed(b, a, SCREENS)
    assert b.client.post(b.url(f"m/{m.id}/"), _form(m)).status_code == 404
    assert b.client.post(a.url(f"m/{m.id}/"), _form(m)).status_code == 403
    with with_tenant(a.tenant):
        assert Message.objects.get().state == "pending"
    assert a.client.get(a.url("api/messages")).json()["items"][0]["state"] == "pending"


def test_three_texts_pasted_at_once_become_three_drafts(two_tenants: tuple[Seat, Seat]) -> None:
    from orders.tests.test_text_customer import THREE

    a, _ = two_tenants
    _load(a)
    with use_clock(FixedClock(T0)):
        assert a.client.post(a.url(), {"text": THREE}).status_code == 303
    drafts = [m.draft for m in _messages(a)]
    assert len(drafts) == 3
    assert [d["customer"]["code"] is not None for d in drafts] == [True, True, True]


def test_row_title_is_customer_then_candidate_then_sender(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    _load(a)
    with use_clock(FixedClock(T0)):
        a.client.post(a.url(), {"text": "상토 삼십포 보내주세요"})
    (m,) = _messages(a)
    assert 'aria-label="1번 보낸 사람 없음' in a.client.get(a.url()).content.decode()

    with with_tenant(a.tenant):
        m.ai = {"customer": ["C006"]}
        m.save(update_fields=["ai"])
    assert 'aria-label="1번 편옥자' in a.client.get(a.url()).content.decode()  # AI 후보

    with use_clock(FixedClock(T0 + timedelta(seconds=20))):
        r = a.client.post(
            a.url(f"m/{m.id}/"), _form(m, customer="C001", delivery_date="2026-04-15")
        )
    assert r.status_code == 303
    writes = a.client.get(a.url("writes/")).content.decode()
    assert "박말순" in writes and "보낸 사람 없음" not in writes and "편옥자" not in writes


def test_ledger_is_read_once_however_many_cards(
    two_tenants: tuple[Seat, Seat], monkeypatch: pytest.MonkeyPatch
) -> None:
    from orders import services

    a, _ = two_tenants
    _load(a)
    reads = []
    real = services.ledger_rows

    def counted() -> list[Row]:
        reads.append(1)
        return real()

    monkeypatch.setattr(services, "ledger_rows", counted)
    with use_clock(FixedClock(T0)):
        a.client.post(a.url(), {"text": BATCH.rsplit("\n", 2)[0]})
        assert a.client.get(a.url()).status_code == 200
        one = len(reads)
        reads.clear()
        a.client.post(a.url(), {"text": BATCH})
        assert a.client.get(a.url()).status_code == 200
    assert len(_messages(a)) == 4
    assert len(reads) == one


def test_card_shows_the_price_list_price_but_leaves_the_order_line_empty(
    two_tenants: tuple[Seat, Seat],
) -> None:
    a, _ = two_tenants
    _load(a)
    assert a.client.post(a.url(), {"text": "[선우길] [오전 5:50] 석회고토 3포"}).status_code == 303
    page = a.client.get(a.url()).content.decode()
    assert "data-list-price>6800</span>" in page
    [m] = _messages(a)
    assert m.draft["lines"][0]["price"] is None
