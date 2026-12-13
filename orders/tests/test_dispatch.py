"""배차표: 회차별 출력, 미기록 확인 주문 표시, 출력 시각 원장, 출력 뒤 변경 표시와 다시 출력."""

import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant

from accounts.testing import Seat, assert_closed, assert_isolated
from connector import snapshots
from connector.models import Helper, Write
from connector.testing import bind_all
from intake.models import LedgerEntry, Message, PrintMark, Printout
from orders import dispatch, parser, reference
from orders.models import OrderLine

pytestmark = pytest.mark.usefixtures("old_drafts")

DATA = Path(__file__).parent / "data" / "reference.json"
T0 = datetime(2026, 4, 14, 0, 0, tzinfo=UTC)
DAY = "--------------- 2026년 4월 14일 화요일 ---------------\n"
SHIP = "2026-04-15"
SHEET_ROW = {
    "received_at": "2026-04-13",
    "customer_code": "C001",
    "customer_name": "박말순",
    "code": "F04",
    "qty": "4",
    "unit": "포",
    "delivery_date": SHIP,
    "seq": "오전",
    "driver": "기사 갑",
}


@pytest.fixture
def two_tenants(two_tenants: tuple[Seat, Seat]) -> tuple[Seat, Seat]:
    for seat in two_tenants:
        bind_all(seat.tenant, "orders")
    return two_tenants


def _say(seat: Seat, line: str, at: timedelta) -> Message:
    """붙여넣고 그대로 확인(배송일은 SHIP)."""
    with use_clock(FixedClock(T0 + at)):
        assert seat.client.post(seat.url(), {"text": DAY + line}).status_code == 303
    with with_tenant(seat.tenant):
        m = Message.objects.filter(state="pending").get()
    d = m.draft
    form = {
        "kind": d["kind"],
        "customer": d["customer"]["code"] or "",
        "lines": str(len(d["lines"])),
        "delivery_date": SHIP,
        "note": d["note"],
        "link": d["selected_links"],
    }
    for i, x in enumerate(d["lines"]):
        form |= {f"code-{i}": x["code"] or "", f"qty-{i}": str(x["qty"]), f"unit-{i}": x["unit"]}
    with use_clock(FixedClock(T0 + at + timedelta(seconds=10))):
        assert seat.client.post(seat.url(f"m/{m.id}/"), form).status_code == 303
    return m


def _board(seat: Seat, round: str | None = None) -> str:
    pick = "" if round is None else f"&round={round}"
    return seat.client.get(seat.url(f"dispatch/?day={SHIP}{pick}")).content.decode()


def _chip(label: str, n: int) -> str:
    return f'>{label} <span class="ax-mono">{n}</span></a>'


def _post(seat: Seat, at: timedelta, **form: str) -> str:
    with use_clock(FixedClock(T0 + at)):
        r = seat.client.post(seat.url("dispatch/"), {"day": SHIP, **form})
    assert r.status_code == 303, r.status_code
    return str(r["Location"])


def test_round_sheets_print_and_reprint(two_tenants: tuple[Seat, Seat]) -> None:
    a, b = two_tenants
    with with_tenant(a.tenant):
        reference.replace(json.loads(DATA.read_text()))
    with with_tenant(a.tenant), use_clock(FixedClock(T0)):
        snapshots.receive("orders", "h", [{"row": 2, "id": "XL1", "values": SHEET_ROW}])
    _say(a, "[선우길] [오전 5:50] 상토 삼십포", timedelta())
    with with_tenant(a.tenant):
        unwritten = OrderLine.objects.get().ref

    board = _board(a)
    assert _chip("오전", 1) in board and "박말순" in board  # 엑셀 회차 칸
    assert _chip("미정", 1) in board
    assert "엑셀에 아직 안 씀" in _board(a, "")
    assert "회차를 정하면 출력" in _board(a, "") and "회차를 정하면 출력" not in _board(a, "오전")

    sheet_url = _post(
        a, timedelta(hours=1), **{f"round-{unwritten}": "오후", "action": "print:오전"}
    )
    page = a.client.get(sheet_url).content.decode()
    assert "4/15 오전 배차표" in page and "박말순" in page and "선우길" not in page
    assert "이전 출력" not in page
    with with_tenant(a.tenant):
        printed = LedgerEntry.objects.get(action=LedgerEntry.Action.PRINTED)
        assert printed.at == T0 + timedelta(hours=1)  # 출력 시각이 원장에
        assert printed.data["lines"] == ["XL1"]
        assert LedgerEntry.objects.get(action="grouped").data["groups"] == {unwritten: "오후"}
    assert _chip("오후", 1) in _board(a)

    _say(a, "[박말순] [오전 9:00] 석회고토 세포로 바꿔줘요", timedelta(hours=2))
    assert "출력 뒤 변경" in _board(a)

    again = _post(a, timedelta(hours=3), action="print:오전")
    page = a.client.get(again).content.decode()
    assert "이전 출력 <span" in page and "4/14 10:00" in page  # 앞선 출력 시각(서울)은 표 위에
    assert page.index("이전 출력") < page.index("<table")
    assert "출력 뒤 변경" not in _board(a)  # 다시 출력하면 표시를 지운다

    with with_tenant(a.tenant):
        pk = Printout.objects.first().pk  # type: ignore[union-attr]
    assert_isolated(b, [f"dispatch/?day={SHIP}"], ["박말순", "선우길"])
    assert_closed(b, a, ["dispatch/", f"dispatch/{pk}/"])
    assert b.client.get(b.url(f"dispatch/{pk}/")).status_code == 404
    assert b.client.post(b.url(f"dispatch/{pk}/"), {}).status_code == 404
    with with_tenant(b.tenant):
        assert not Printout.objects.exists()

    with with_tenant(a.tenant):
        refs = list(OrderLine.objects.values_list("ref", flat=True))
        grouped = LedgerEntry.objects.filter(action="grouped").count()
    rounds = {f"round-{x}": "오후" for x in refs}  # A 의 줄 id 를 B 가 보낸다
    sheet = _post(b, timedelta(hours=4), **rounds, action="print:오후")
    assert "empty=" in sheet  # 실을 주문이 없으니 0줄 배차표를 만들지 않는다
    assert "박말순" not in b.client.get(sheet).content.decode()
    with with_tenant(b.tenant):
        assert not Printout.objects.exists()
        assert not PrintMark.objects.exists()
        assert not LedgerEntry.objects.filter(action="grouped").exists()
    with with_tenant(a.tenant):
        assert LedgerEntry.objects.filter(action="grouped").count() == grouped


def test_driver_is_saved_shown_again_and_printed(two_tenants: tuple[Seat, Seat]) -> None:
    """기사 칸(#64): 넣고 저장 → 다시 열어도 남고 출력에 나온다. 남의 줄 id 는 알린다."""
    a, b = two_tenants
    with with_tenant(a.tenant):
        snapshots.receive("orders", "h", [{"row": 2, "id": "XL1", "values": SHEET_ROW}])
    assert 'name="driver-XL1" class="sc-input" value="기사 갑"' in _board(a, "오전")  # 엑셀 기사 칸

    _post(a, timedelta(), action="round", **{"driver-XL1": "  김 기사 "})
    assert 'name="driver-XL1" class="sc-input" value="김 기사"' in _board(a, "오전")
    _post(a, timedelta(minutes=1), action="round", **{"driver-XL1": "김 기사"})  # 같은 값
    with with_tenant(a.tenant):
        named = LedgerEntry.objects.get(action=LedgerEntry.Action.DRIVER)
        assert named.data["drivers"] == {"XL1": "김 기사"}

    sheet = _post(a, timedelta(minutes=2), action="print:오전", **{"driver-XL1": "이 기사"})
    page = a.client.get(sheet).content.decode()
    assert "<td>이 기사</td>" in page  # 출력하며 바꾼 기사도 실린다

    with use_clock(FixedClock(T0)):
        r = b.client.post(b.url("dispatch/"), {"day": SHIP, "driver-XL1": "남의 기사"})
    assert r.status_code == 303
    assert (
        "1줄은 그 사이 배차표에서 빠져 저장하지 않았습니다" in b.client.session["ax_notice"]["text"]
    )
    with with_tenant(b.tenant):
        assert not PrintMark.objects.exists()
        assert not LedgerEntry.objects.filter(action=LedgerEntry.Action.DRIVER).exists()
    with with_tenant(a.tenant):
        assert PrintMark.objects.get(item_id="XL1").driver == "이 기사"


def test_save_notice_tells_what_moved_and_skips_only_the_missing_line(
    two_tenants: tuple[Seat, Seat],
) -> None:
    """저장 알림은 옮긴 회차·줄 수·기사 줄 수를 말하고(#55-5), 그 사이 빠진 줄은 그 줄만 알리고
    나머지는 저장된다(#111-16)."""
    a, _ = two_tenants
    with with_tenant(a.tenant):
        snapshots.receive("orders", "h", [{"row": 2, "id": "XL1", "values": SHEET_ROW}])
    _post(a, timedelta(), **{"round-XL1": "오후", "driver-XL1": "김 기사", "driver-GONE": "아무개"})
    text = a.client.session["ax_notice"]["text"]
    assert text == (
        "오후로 1줄 옮겼습니다. 기사 1줄을 저장했습니다. "
        "1줄은 그 사이 배차표에서 빠져 저장하지 않았습니다. 나머지는 저장했습니다."
    )
    with with_tenant(a.tenant):
        mark = PrintMark.objects.get(item_id="XL1")
        assert (mark.group, mark.driver) == ("오후", "김 기사")
        assert not PrintMark.objects.filter(item_id="GONE").exists()
    _post(a, timedelta(minutes=1), **{"round-XL1": "오후", "driver-XL1": "김 기사"})
    assert a.client.session["ax_notice"]["text"] == "바뀐 것이 없습니다."
    _post(a, timedelta(minutes=2), **{"round-XL1": ""})
    assert a.client.session["ax_notice"]["text"] == "미정으로 1줄 옮겼습니다."


def test_round_of_prefers_pick_over_sheet_column() -> None:
    row = parser.Row(id="X", received_at="2026-04-13", seq="오전")
    assert dispatch.round_of(row, {}) == "오전"
    assert dispatch.round_of(row, {"X": "오후"}) == "오후"
    assert dispatch.round_of(parser.Row(id="Y", received_at="2026-04-13", seq="3"), {}) == ""


def test_bad_round_is_rejected(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    r = a.client.post(a.url("dispatch/"), {"day": SHIP, "action": "print:저녁"})
    assert r.status_code == 400


def test_manual_write_line_is_not_counted_twice(two_tenants: tuple[Seat, Seat]) -> None:
    """직접 넣음으로 닫힌 쓰기의 줄은 미기록으로 더하지 않는다 — 손으로 넣은 엑셀 줄 하나만."""
    a, _ = two_tenants
    with with_tenant(a.tenant):
        reference.replace(json.loads(DATA.read_text()))
    m = _say(a, "[선우길] [오전 5:50] 상토 삼십포", timedelta())
    # 손으로 친 줄에 도우미가 새 id 를 채우는 테넌트 — 도우미는 켤 때 사본을 먼저 보낸다
    with with_tenant(a.tenant), use_clock(FixedClock(T0)):
        Helper.objects.create(client_id="h", seen_at=T0)
        snapshots.receive("orders", "g", [])
    with use_clock(FixedClock(T0 + timedelta(minutes=1))):
        assert (
            a.client.post(a.url(f"m/{m.id}/"), {"action": "manual", "sure": "1"}).status_code == 303
        )
    with with_tenant(a.tenant):
        line = OrderLine.objects.get()
        hand = {
            "received_at": "2026-04-14",
            "customer_code": line.customer_code,
            "customer_name": line.customer_name,
            "code": line.code,
            "qty": str(line.qty),
            "unit": line.unit,
            "delivery_date": SHIP,
        }
    with with_tenant(a.tenant), use_clock(FixedClock(T0 + timedelta(minutes=2))):
        snapshots.receive("orders", "h", [{"row": 2, "id": "XL9", "values": hand}])
        rows = dispatch.board(date(2026, 4, 15)).lines
    assert [(x.row["id"], x.unwritten) for x in rows] == [("XL9", False)]


def test_round_with_nothing_to_load_is_not_printed(two_tenants: tuple[Seat, Seat]) -> None:
    """회차가 정해지지 않은 줄뿐이면 출력하지 않고 빈 상태(#29)."""
    a, _ = two_tenants
    with with_tenant(a.tenant):
        snapshots.receive(
            "orders", "h", [{"row": 2, "id": "XL1", "values": SHEET_ROW | {"seq": ""}}]
        )
    to = _post(a, timedelta(), action="print:오후", **{"round-XL1": ""})
    assert "/dispatch/?" in to and "empty=" in to
    with with_tenant(a.tenant):
        assert not Printout.objects.exists()
    page = a.client.get(to).content.decode()
    assert "4/15 오후에 실을 주문이 없어 출력하지 않았습니다." in page
    assert "출력 <time" not in page

    to = _post(a, timedelta(minutes=1), action="print:오후", **{"round-XL1": "오후"})
    with with_tenant(a.tenant):
        assert Printout.objects.get().group == "오후"  # 고르고 출력하면 나온다


def test_board_defaults_to_next_delivery_day(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    later = SHEET_ROW | {"delivery_date": "2026-04-17"}
    with with_tenant(a.tenant):
        snapshots.receive("orders", "h", [{"row": 2, "id": "XL1", "values": later}])
    with use_clock(FixedClock(T0)):
        page = a.client.get(a.url("dispatch/")).content.decode()
    assert 'name="day" value="2026-04-17"' in page
    with with_tenant(a.tenant), use_clock(FixedClock(T0)):
        assert dispatch.next_day(date(2026, 4, 18)) == date(2026, 4, 19)  # 잡힌 날 없으면 내일


def test_board_skips_delivery_dates_that_are_not_dates(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    rows = [
        {"row": 2, "id": "XL1", "values": SHEET_ROW | {"delivery_date": "4/15"}},
        {"row": 3, "id": "XL2", "values": SHEET_ROW | {"delivery_date": "내일"}},
    ]
    with with_tenant(a.tenant):
        snapshots.receive("orders", "h", rows)
    with use_clock(FixedClock(T0)):
        r = a.client.get(a.url("dispatch/"))
    assert r.status_code == 200
    assert 'name="day" value="2026-04-15"' in r.content.decode()  # 잡힌 날 없으면 내일


def test_both_rows_with_the_same_excel_id_are_on_the_board(
    two_tenants: tuple[Seat, Seat],
) -> None:
    a, _ = two_tenants
    rows = [
        {"row": 2, "id": "XL1", "values": SHEET_ROW},
        {"row": 3, "id": "XL1", "values": SHEET_ROW | {"code": "M05", "qty": "30"}},  # 손으로 넣음
    ]
    with with_tenant(a.tenant):
        reference.replace(json.loads(DATA.read_text()))
        snapshots.receive("orders", "h", rows)
        lines = dispatch.board(date.fromisoformat(SHIP)).lines
    assert [(x.row["item"], x.row["duplicated"], x.round) for x in lines] == [
        ("석회고토 20kg", True, "오전"),
        ("원예용 상토 50L", True, "오전"),
    ]
    page = _board(a, "오전")
    assert page.count('<span class="sc-badge sc-badge--danger">엑셀에 겹친 줄</span>') == 2


def test_change_waiting_for_excel_shows_new_qty_marked(two_tenants: tuple[Seat, Seat]) -> None:
    """변경 직후 엑셀에 아직 안 쓰인 줄은 새 수량과 「엑셀 반영 전」(#94)."""
    a, _ = two_tenants
    with with_tenant(a.tenant):
        reference.replace(json.loads(DATA.read_text()))
    with with_tenant(a.tenant), use_clock(FixedClock(T0)):
        snapshots.receive("orders", "h", [{"row": 2, "id": "XL1", "values": SHEET_ROW}])
    _say(a, "[박말순] [오전 9:00] 석회고토 세포로 바꿔줘요", timedelta(hours=1))
    with with_tenant(a.tenant):
        (line,) = dispatch.board(date.fromisoformat(SHIP)).lines
    assert (line.row["qty"], line.pending, line.unwritten, line.round) == (
        "3포",
        True,
        False,
        "오전",
    )
    assert "엑셀 반영 전" in _board(a, "오전")

    page = a.client.get(_post(a, timedelta(hours=2), action="print:오전")).content.decode()
    assert "석회고토 20kg 3포" in page and "엑셀 반영 전" in page

    with with_tenant(a.tenant):
        Write.objects.update(status=Write.Status.DONE, updated_at=T0 + timedelta(hours=3))
        assert dispatch.board(date.fromisoformat(SHIP)).lines[0].pending  # 사본이 더 옛것
        written = SHEET_ROW | {"qty": "3"}
        with use_clock(FixedClock(T0 + timedelta(hours=4))):
            snapshots.receive("orders", "h2", [{"row": 2, "id": "XL1", "values": written}])
        (line,) = dispatch.board(date.fromisoformat(SHIP)).lines
    assert (line.row["qty"], line.pending) == ("3포", False)


def test_relative_day_words_get_their_date_on_the_printout(two_tenants: tuple[Seat, Seat]) -> None:
    """출력물 비고의 「내일」 같은 말엔 받은 날 기준 실제 날짜를 붙인다(#96)."""
    a, _ = two_tenants
    with with_tenant(a.tenant):
        reference.replace(json.loads(DATA.read_text()))
    _say(a, "[선우길] [오전 5:50] 상토 삼십포 내일 오전까지", timedelta())
    with with_tenant(a.tenant):
        ref = OrderLine.objects.get().ref
    to = _post(a, timedelta(hours=1), **{f"round-{ref}": "오전", "action": "print:오전"})
    page = a.client.get(to).content.decode()
    assert "내일(4/15) 오전까지" in page


def test_dated_marks_only_relative_words() -> None:
    assert parser.dated("오늘 오후, 모레 꼭", "2026-04-30") == "오늘(4/30) 오후, 모레(5/2) 꼭"
    assert parser.dated("내일(4/15)", "2026-04-14") == "내일(4/15)"  # 이미 붙은 날짜
    assert (
        parser.dated("내일", "") == "내일"
        and parser.dated("화요일", "2026-04-14") == "화요일(4/14)"
    )


def test_printout_shows_twin_value_and_old_village(two_tenants: tuple[Seat, Seat]) -> None:
    """지난 출력의 줄에는 `village` 가 있고 그때의 `twin` 은 겹친 줄 표시다."""
    a, _ = two_tenants
    rows = [
        {"customer": "박말순", "village": "솔내읍", "twin": True},
        {"customer": "선우길", "twin": "새터", "duplicated": False},
        {"customer": "반영순", "twin": "", "duplicated": False},
    ]
    with with_tenant(a.tenant):
        p = Printout.objects.create(
            flow=dispatch.FLOW, day=date.fromisoformat(SHIP), group="오전", at=T0, rows=rows
        )
    page = a.client.get(a.url(f"dispatch/{p.pk}/")).content.decode()
    assert "<strong>박말순</strong> · 솔내읍</td>" in page
    assert "<strong>선우길</strong> · 새터</td>" in page
    assert "<strong>반영순</strong></td>" in page
