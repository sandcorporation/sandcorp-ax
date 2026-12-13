"""도우미 없는 쓰기 대기: 엑셀로 내려받기, 직접 넣음 여럿 닫기, 닫은 줄이 앱 장부에 남기."""

from __future__ import annotations

import io
import json
import re
from datetime import date, datetime, timedelta
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

import pytest
from openpyxl import load_workbook
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant

from accounts.testing import Seat, assert_closed, assert_isolated, seat
from connector import jobs, snapshots, writes
from connector.models import ColumnMap, Helper, Job, Write
from intake import flows
from intake.models import LedgerEntry, Message
from intake.tests.test_ledger_copy import (
    DAY,
    FARM_BOOK,
    FARM_MAP,
    OFFICE_BOOK,
    OFFICE_MAP,
    T0,
    Choices,
    filed,
)
from intake.tests.test_ledger_upload import send, xlsx
from orders import dispatch, prices, reference, services
from orders.models import OrderLine

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.usefixtures("recorded_drafts")]

DATA = Path(__file__).parent / "data" / "reference.json"
EXPORT = "w/orders/writes/export/"
CLOSE = "w/orders/writes/close/"
SHIP = "2026-04-15"

_HEAD = ["주문번호", "접수일", "거래처코드", "품목코드", "수량", "단위", "배송일", "단가", "기사"]
# 손으로 쓰는 열(기사·비고)과 맞추지 않는 열(메모)이 있는 농자재 주문 탭.
FARM_FULL: dict[str, list[list[Any]]] = FARM_BOOK | {
    "주문": [
        [*_HEAD, "비고", "메모"],
        [
            "XL1",
            datetime(2026, 4, 13),
            "C1",
            "F03",
            4,
            "포",
            datetime(2026, 4, 15),
            None,
            "@김기사",
            "+문 앞",
            "손 메모",
        ],
    ]
}
FARM_FULL_MAP: Choices = FARM_MAP | {
    "주문": (
        "orders",
        "A",
        FARM_MAP["주문"][2] | {"H": "price", "I": "driver", "J": "note"},
    )
}


def _filed(book: dict[str, list[list[Any]]], choices: Choices) -> Seat:
    """사본 때를 시험 시각으로 — 닫은 때와 앞뒤를 가린다."""
    with use_clock(FixedClock(T0)):
        return filed(book, choices)


def _paste(who: Seat, line: str, at: timedelta = timedelta(), day: str = DAY) -> Message:
    with use_clock(FixedClock(T0 + at)):
        assert who.client.post(who.url(), {"text": day + line}).status_code == 303
    with with_tenant(who.tenant):
        found = Message.objects.order_by("-paste__pasted_at", "-position").first()
    assert found is not None
    return found


def _confirm(who: Seat, message: Message, at: timedelta, **change: str) -> None:
    """화면이 채워 보내는 값으로 확인(`change` 는 고친 칸)."""
    with with_tenant(who.tenant):
        form = flows.of(message).confirm_form(message)
    data = dict(form.lists()) | change
    with use_clock(FixedClock(T0 + at)):
        r = who.client.post(who.url(f"m/{message.pk}/"), data)
    assert r.status_code == 303, r.content.decode()[:2000]


def _order(who: Seat, line: str, minute: int = 0, **change: str) -> str:
    """붙여넣고 확인한 뒤 그 건이 쓰라고 한 줄 id(하나)."""
    message = _paste(who, line, timedelta(minutes=minute))
    _confirm(who, message, timedelta(minutes=minute, seconds=20), **change)
    with with_tenant(who.tenant):
        [ref] = Write.objects.get(message=message).lines
    return str(ref)


def _download(who: Seat) -> list[list[Any]]:
    with use_clock(FixedClock(T0 + timedelta(hours=1))):
        r = who.client.get(who.url(EXPORT))
    assert r.status_code == 200, r.status_code
    assert r["Content-Disposition"].startswith("attachment")
    book = load_workbook(io.BytesIO(r.content))
    assert len(book.worksheets) == 1
    return [[c.value for c in row] for row in book.worksheets[0].iter_rows()]


def _by_id(rows: list[list[Any]], column: str) -> dict[str, dict[str, Any]]:
    head = [str(h) for h in rows[0]]
    named = [dict(zip(head, row, strict=True)) for row in rows[1:]]
    ids = [str(r[column]) for r in named]
    assert len(ids) == len(set(ids)), ids
    return dict(zip(ids, named, strict=True))


def _asked(who: Seat) -> tuple[list[str], list[str]]:
    """확인 칸에 실린 (건, 단가 일감) id."""
    with use_clock(FixedClock(T0 + timedelta(hours=1))):
        context = who.client.get(who.url("writes/?close=1")).context
    closing = context["closing"]
    if closing is None:
        return [], []
    return [x.id for x in closing.writes], [x.id for x in closing.jobs]


def _close(who: Seat, at: timedelta = timedelta(hours=1)) -> None:
    message_ids, job_ids = _asked(who)
    with use_clock(FixedClock(T0 + at)):
        r = who.client.post(who.url(CLOSE), {"sure": "1", "m": message_ids, "j": job_ids})
    assert r.status_code == 303, r.status_code


def _ledger(who: Seat) -> dict[str, Any]:
    with with_tenant(who.tenant):
        return {r.id: r for r in services.ledger_rows()}


def _board(who: Seat) -> dict[str, Any]:
    with with_tenant(who.tenant):
        return {x.row["id"]: x for x in dispatch.board(date(2026, 4, 15)).lines}


def test_columns_follow_the_order_mapping_with_one_row_per_line() -> None:
    admin = _filed(FARM_FULL, FARM_FULL_MAP)
    new = _order(admin, "[박말순] [오전 9:00] 고토 6포")
    assert _order(admin, "[박말순] [오전 9:05] 고토 8포로 변경해주세요", 5, link="XL1") == "XL1"
    assert _order(admin, "[박말순] [오전 9:10] 고토 9포로 변경해주세요", 10, link="XL1") == "XL1"

    rows = _download(admin)
    assert rows[0] == [*_HEAD, "비고", "메모", "구분"]
    found = _by_id(rows, "주문번호")
    assert set(found) == {"XL1", new}
    changed, added = found["XL1"], found[new]
    assert (changed["구분"], changed["수량"]) == ("고침", 9)
    assert (changed["기사"], changed["메모"]) == ("@김기사", None)
    assert changed["비고"].startswith("+문 앞 / 변경")  # 앱이 덧붙인 변경 기록
    assert (added["구분"], added["수량"], added["거래처코드"], added["품목코드"]) == (
        "새 줄",
        6,
        "C1",
        "F03",
    )
    assert added["접수일"] == datetime(2026, 4, 14)


def test_download_changes_nothing() -> None:
    admin = _filed(FARM_FULL, FARM_FULL_MAP)
    _order(admin, "[박말순] [오전 9:00] 고토 6포")
    first = _download(admin)
    assert _download(admin) == first
    with with_tenant(admin.tenant):
        [write] = Write.objects.select_related("job")
        assert write.job is not None
        assert (write.status, write.job.status) == ("waiting", "open")


def test_cancel_of_an_order_never_in_excel_is_left_out() -> None:
    admin = _filed(FARM_FULL, FARM_FULL_MAP)
    ref = _order(admin, "[박말순] [오전 9:00] 고토 6포")
    assert _order(admin, "[박말순] [오전 9:05] 6포 취소해주세요", 5, link=ref) == ref
    assert _order(admin, "[박말순] [오전 9:10] 4포 취소해주세요", 10, link="XL1") == "XL1"

    found = _by_id(_download(admin), "주문번호")
    assert {k: (v["구분"], v["수량"]) for k, v in found.items()} == {"XL1": ("취소", 4)}


def test_price_jobs_are_changes_that_keep_hand_written_cells() -> None:
    admin = _filed(FARM_FULL, FARM_FULL_MAP)
    with with_tenant(admin.tenant), use_clock(FixedClock(T0)):
        prices.set_price("XL1", 13000)

    row = _by_id(_download(admin), "주문번호")["XL1"]
    assert (row["구분"], row["단가"], row["수량"], row["기사"]) == ("고침", 13000, 4, "@김기사")


def test_a_typed_price_is_downloaded_even_without_a_price_column() -> None:
    admin = _filed(FARM_BOOK, FARM_MAP)
    ref = _order(admin, "[박말순] [오전 9:00] 고토 6포")
    with with_tenant(admin.tenant), use_clock(FixedClock(T0)):
        prices.set_price(ref, 13000)

    assert _by_id(_download(admin), "주문번호")[ref]["단가"] == 13000


def test_unpriced_lines_are_counted_beside_download_and_in_the_close_box() -> None:
    admin = _filed(FARM_FULL, FARM_FULL_MAP)
    ref = _order(admin, "[박말순] [오전 9:00] 고토 6포")
    told = 'data-unpriced>단가 빈 줄 <span class="ax-mono">1</span>건'

    def pages() -> list[str]:
        with use_clock(FixedClock(T0 + timedelta(hours=1))):
            return [
                admin.client.get(admin.url(f"writes/{q}")).content.decode()
                for q in ("", "?close=1")
            ]

    plain, closing = pages()
    assert plain.count(told) == 1 and closing.count(told) == 2
    assert f'href="{admin.url("prices/")}">단가 확인 필요</a>' in plain

    with with_tenant(admin.tenant), use_clock(FixedClock(T0)):
        prices.set_price(ref, 13000)
    assert all("data-unpriced" not in page for page in pages())


def test_cells_that_look_like_formulas_stay_text() -> None:
    admin = _filed(FARM_FULL, FARM_FULL_MAP)
    ref = _order(admin, "[박말순] [오전 9:00] 고토 6포", note="=1+1")
    with with_tenant(admin.tenant), use_clock(FixedClock(T0)):
        prices.set_price("XL1", 13000)  # 손으로 쓴 칸이 있는 줄도 싣는다

    with use_clock(FixedClock(T0 + timedelta(hours=1))):
        content = admin.client.get(admin.url(EXPORT)).content
    sheet = load_workbook(io.BytesIO(content)).worksheets[0]
    cells = {c.value: c for row in sheet.iter_rows() for c in row}
    for text in ("=1+1", "@김기사", "+문 앞"):
        assert cells[text].data_type == "s", text
    assert ref in cells


def test_without_an_order_mapping_the_common_model_columns_are_used() -> None:
    who = seat("alpha")
    with with_tenant(who.tenant):
        reference.replace(json.loads(DATA.read_text()))
    message = _paste(who, "[박말순] [오전 7:02] 복합비료 세포")
    _confirm(who, message, timedelta(seconds=20))

    rows = _download(who)
    assert rows[0][:5] == ["id", "받은 날", "거래처 코드", "품목 코드", "수량"]
    assert rows[0][-4:] == ["회차", "기사", "출고", "구분"]
    assert [r[-1] for r in rows[1:]] == ["새 줄"]


@pytest.mark.parametrize(
    ("line", "qty"),
    [
        ("원예용 상토 13포 B101,B102호로", "13"),
        ("석회고토 21포 본관, 별관 3층으로", "21"),
        ("원예용 상토 10포 보내주세요", "10"),
    ],
)
def test_the_whole_written_line_reaches_excel(line: str, qty: str) -> None:
    who = seat("alpha")
    with with_tenant(who.tenant):
        reference.replace(json.loads(DATA.read_text()))
    message = _paste(who, f"[박말순] [오전 9:00] {line}")
    # 두 곳이면 곳마다인지 합친 수인지 고른다
    picked = {"qty-0": qty, "unit-0": "포", "ask-places": "total"}
    _confirm(who, message, timedelta(seconds=20), **picked)

    head, row = _download(who)  # 손으로 옮기는 엑셀
    assert dict(zip(head, row, strict=True))["받은 품목 글"] == line
    with with_tenant(who.tenant):  # 도우미가 쓰는 일감
        job = Write.objects.select_related("job").get(message=message).job
    assert job is not None
    [written] = job.payload["lines"]
    assert written["cells"]["item_raw"] == line


@pytest.mark.parametrize("edited", [None, "경비실에 맡기세요"])
def test_a_request_without_an_item_reaches_the_note_everywhere(edited: str | None) -> None:
    ask = "비 오면 비닐 덮어 주세요. 전화 먼저 주세요"
    who = seat("alpha")
    with with_tenant(who.tenant):
        reference.replace(json.loads(DATA.read_text()))
    message = _paste(who, f"[편옥자] [오전 9:00] 석회고토 3포 부탁드려요\n{ask}")
    card = who.client.get(who.url()).content.decode()
    assert f'name="note" class="sc-input" value="{ask}"' in card
    change = {"lines": "1"} | ({} if edited is None else {"note": edited})  # 비닐 줄은 뺀다
    _confirm(who, message, timedelta(seconds=20), **change)
    note = edited or ask

    head, row = _download(who)
    assert dict(zip(head, row, strict=True))["비고"] == note
    with with_tenant(who.tenant):
        job = Write.objects.select_related("job").get(message=message).job
        line = OrderLine.objects.get(message=message)
    assert job is not None
    assert job.payload["lines"][0]["cells"]["note"] == note
    day = line.delivery_on
    assert note in who.client.get(who.url(f"dispatch/?day={day}")).content.decode()


def test_a_dropped_line_survives_a_blocked_confirm() -> None:
    door = "공동현관 비밀번호 1234 누르고 들어오세요"
    who = seat("alpha")
    with with_tenant(who.tenant):
        reference.replace(json.loads(DATA.read_text()))
    message = _paste(who, f"[편옥자] [오전 9:00] 석회고토 3포\n{door}\n석회고토")
    with with_tenant(who.tenant):
        data = dict(flows.of(message).confirm_form(message).lists())
    url = who.url(f"m/{message.pk}/")
    blocked = who.client.post(url, data | {"drop-1": "1"})  # 셋째 줄은 수량이 비어 막힌다
    assert blocked.status_code == 400
    card = blocked.content.decode()
    # 막힌 화면이 다시 보내는 값: 남은 두 줄, 원래 줄 번호와 옮겨 적은 비고
    again = {k: v for k, v in data.items() if not k.endswith(("-0", "-1", "-2"))} | {"lines": "2"}
    for i, src in enumerate((0, 2)):
        again |= {f"{key}-{i}": data[f"{key}-{src}"] for key in ("code", "qty", "unit")}
    again |= {k: v for k, v in re.findall(r'name="(at-\d)" value="(\d)"', card)}
    again |= {"qty-1": "2", "unit-1": "포"}
    again["note"] = re.findall(r'name="note" class="sc-input" value="([^"]*)"', card)[0]
    again["gone"] = re.findall(r'name="gone" value="(\d+)"', card)  # 뺀 줄은 번호로 간다(#432)
    with use_clock(FixedClock(T0 + timedelta(seconds=40))):
        assert who.client.post(url, again).status_code == 303

    head, *rows = _download(who)
    named = [dict(zip(head, row, strict=True)) for row in rows]
    moved = f"뺀 줄: {door}"  # 막혔다 다시 보내도 한 번만 적는다
    lines = [(r["받은 품목 글"], r["비고"]) for r in named]
    assert sorted(lines) == [("석회고토", moved), ("석회고토 3포", moved)]
    with with_tenant(who.tenant):
        job = Write.objects.select_related("job").get(message=message).job
        day = OrderLine.objects.filter(message=message)[0].delivery_on
    assert job is not None
    assert [x["cells"]["note"] for x in job.payload["lines"]] == [moved, moved]
    assert door in who.client.get(who.url(f"dispatch/?day={day}")).content.decode()


@pytest.mark.parametrize("typed", ["경비실에 맡기세요", "뒷문에 놔 주세요"])
def test_a_note_typed_on_a_change_reaches_excel_and_dispatch(typed: str) -> None:
    first = "뒷문에 놔 주세요"
    kept = first if typed == first else f"{first} / {typed}"  # 적힌 말은 되풀이하지 않는다
    who = seat("alpha")
    with with_tenant(who.tenant):
        reference.replace(json.loads(DATA.read_text()))
    ref = _order(who, "[편옥자] [오전 9:00] 석회고토 3포", note=first)
    message = _paste(who, "[편옥자] [오전 9:10] 석회고토 3포 말고 4포", timedelta(minutes=1))
    _confirm(who, message, timedelta(minutes=2), note=typed)

    row = _by_id(_download(who), "비고")
    [note] = row
    assert note.startswith(f"{kept} / 변경(") and note.endswith("3포 → 4포")
    with with_tenant(who.tenant):
        job = Write.objects.select_related("job").get(message=message).job
        day = OrderLine.objects.get(ref=ref).delivery_on
    assert job is not None
    assert job.payload["lines"][0]["cells"]["note"] == note
    assert kept in who.client.get(who.url(f"dispatch/?day={day}")).content.decode()


def test_a_change_keeps_the_dated_note_of_each_day() -> None:
    who = seat("alpha")
    with with_tenant(who.tenant):
        reference.replace(json.loads(DATA.read_text()))
    ref = _order(who, "[편옥자] [오전 9:00] 석회고토 3포", note="내일 문 앞(4/15)")
    next_day = timedelta(days=1)
    message = _paste(
        who,
        "[편옥자] [오전 9:10] 석회고토 3포 말고 4포로요. 내일 문 앞",
        next_day,
        day="--------------- 2026년 4월 15일 수요일 ---------------\n",
    )
    _confirm(who, message, next_day + timedelta(minutes=1), note="내일 문 앞(4/16)")

    [note] = _by_id(_download(who), "비고")
    # 날짜는 읽기가 비고에 붙여 온다. 같은 말이라도 날이 다르면 둘 다 남는다
    assert note.startswith("내일 문 앞(4/15) / 내일 문 앞(4/16) / 변경(")
    with with_tenant(who.tenant):
        day = OrderLine.objects.get(ref=ref).delivery_on
    page = who.client.get(who.url(f"dispatch/?day={day}")).content.decode()
    assert "내일 문 앞(4/15) / 내일 문 앞(4/16)" in page


class _CardFields(HTMLParser):
    """확인 카드 폼에서 사람에게 보이는 칸 이름."""

    def __init__(self, action: str) -> None:
        super().__init__()
        self.action, self.inside, self.names = action, False, set[str]()
        self.off: list[bool] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = dict(attrs)
        if tag == "form":
            self.inside = (a.get("action") or "").endswith(self.action)
        off = "hidden" in a or "disabled" in a or bool(self.off and self.off[-1])
        seen = self.inside and not off and a.get("type") != "hidden"
        if seen and tag in ("input", "select", "textarea") and a.get("name"):
            self.names.add(str(a["name"]))
        if tag not in ("input", "br", "img", "hr", "meta", "link", "source", "wbr"):
            self.off.append(off)

    def handle_endtag(self, tag: str) -> None:
        if tag == "form":
            self.inside = False
        if self.off:
            self.off.pop()


def test_every_field_shown_on_a_change_card_is_applied() -> None:
    """변경 카드에 칸을 늘리면 여기에 반영 확인을 더해야 한다(#368·#372)."""
    who = seat("alpha")
    with with_tenant(who.tenant):
        reference.replace(json.loads(DATA.read_text()))
    ref = _order(who, "[편옥자] [오전 9:00] 석회고토 3포")
    message = _paste(who, "[편옥자] [오전 9:10] 석회고토 3포 말고 4포", timedelta(minutes=1))
    typed = {
        "kind": "change",
        "customer": "C006",
        "link": ref,
        "code-0": "F03",
        "qty-0": "5",
        "unit-0": "포",
        "delivery_date": "2026-04-20",
        "note": "후문",
    }
    card = _CardFields(f"m/{message.pk}/")
    card.feed(who.client.get(who.url(f"?m={message.pk}")).content.decode())
    assert card.names - {"customer_other"} == set(typed)

    _confirm(who, message, timedelta(minutes=2), **typed)

    with with_tenant(who.tenant):
        line = OrderLine.objects.get(ref=ref)
        job = Write.objects.select_related("job").get(message=message).job
    assert (line.code, int(line.qty), line.unit, line.customer_code) == ("F03", 5, "포", "C006")
    assert str(line.delivery_on) == "2026-04-20"
    assert line.note.startswith("후문 / 변경(")
    assert line.note.endswith("3포 → 5포, 배송 4/15 → 4/20")
    assert job is not None
    cells = job.payload["lines"][0]["cells"]
    assert cells["delivery_date"] == "2026-04-20"
    [row] = _by_id(_download(who), "비고").values()
    assert (row["비고"], row["품목 코드"], row["수량"]) == (line.note, "F03", 5)
    assert str(row["배송일"])[:10] == "2026-04-20"
    page = who.client.get(who.url("dispatch/?day=2026-04-20")).content.decode()
    assert "가축분퇴비" in page and "후문" in page


def test_an_order_card_turned_into_a_change_keeps_one_line_and_no_guessed_date() -> None:
    who = seat("alpha")
    with with_tenant(who.tenant):
        reference.replace(json.loads(DATA.read_text()))
    ref = _order(who, "[편옥자] [오전 9:00] 석회고토 3포", delivery_date="2026-04-17")
    message = _paste(who, "[편옥자] [오전 9:10] 석회고토 4포\n복합비료 2포", timedelta(minutes=1))
    with with_tenant(who.tenant):
        data = dict(flows.of(message).confirm_form(message).lists())
    assert data["delivery_date"] == ["2026-04-15"]  # 날짜 말이 없어 채운 다음날
    data |= {"kind": ["change"], "link": [ref], "delivery_date": [""]}  # 화면이 채운 날을 비운다

    blocked = who.client.post(who.url(f"m/{message.pk}/"), data)

    html = blocked.content.decode()
    assert blocked.status_code == 400 and "바꿀 품목은 1줄" in html
    # 채운 다음날은 새 주문의 것 — 변경 카드에는 비어 있다
    assert re.search(r'name="delivery_date" type="date" class="sc-input" value=""', html)
    _confirm(who, message, timedelta(minutes=2), kind="change", link=ref,
             delivery_date="", **{"drop-1": "1"})  # fmt: skip
    with with_tenant(who.tenant):
        line = OrderLine.objects.get(ref=ref)
    assert (int(line.qty), str(line.delivery_on)) == (4, "2026-04-17")


def test_a_change_date_typed_as_the_guessed_day_survives_a_blocked_confirm() -> None:
    who = seat("alpha")
    with with_tenant(who.tenant):
        reference.replace(json.loads(DATA.read_text()))
    ref = _order(who, "[편옥자] [오전 9:00] 석회고토 3포", delivery_date="2026-04-17")
    message = _paste(who, "[편옥자] [오전 9:10] 석회고토 4포", timedelta(minutes=1))
    with with_tenant(who.tenant):
        data = dict(flows.of(message).confirm_form(message).lists())
    data |= {"kind": ["change"], "delivery_date": ["2026-04-15"]}  # 채운 날과 같은 날을 사람이 넣음
    data.pop("link", None)

    blocked = who.client.post(who.url(f"m/{message.pk}/"), data)

    html = blocked.content.decode()
    assert blocked.status_code == 400 and "바꿀 기존 주문" in html
    assert re.search(r'name="delivery_date" type="date" class="sc-input" value="2026-04-15"', html)
    _confirm(who, message, timedelta(minutes=2), kind="change", link=ref)
    with with_tenant(who.tenant):
        assert str(OrderLine.objects.get(ref=ref).delivery_on) == "2026-04-15"


def _text_date_book(text: str) -> Seat:
    """배송일 칸이 날짜가 아닌 글인 주문 탭."""
    head, row = FARM_FULL["주문"]
    at = head.index("배송일")
    return _filed(FARM_FULL | {"주문": [head, [*row[:at], text, *row[at + 1 :]]]}, FARM_FULL_MAP)


def test_a_text_delivery_date_stays_through_inquiry_change_and_cancel() -> None:
    text = "4월 15일 오전 중"
    admin = _text_date_book(text)
    asked = "[박말순] [오전 9:00] 고토 언제 오나요"
    assert _order(admin, asked, kind="inquiry", link="XL1") == "XL1"
    assert _order(admin, "[박말순] [오전 9:05] 고토 8포로 변경해주세요", 5, link="XL1") == "XL1"
    assert _order(admin, "[박말순] [오전 9:10] 8포 취소해주세요", 10, link="XL1") == "XL1"

    changed = _by_id(_download(admin), "주문번호")["XL1"]
    assert (changed["구분"], changed["배송일"]) == ("취소", text)


def test_a_new_delivery_date_over_a_text_one_records_both() -> None:
    admin = _text_date_book("4/15")
    line = "[박말순] [오전 9:05] 고토 8포로 변경해주세요"
    assert _order(admin, line, link="XL1", delivery_date="2026-04-20") == "XL1"

    changed = _by_id(_download(admin), "주문번호")["XL1"]
    assert changed["배송일"] == datetime(2026, 4, 20)
    assert "배송 4/15 → 4/20" in changed["비고"]


# 사본이 오기 전에 같은 주문을 또 바꾼다(#379)
def _changed_twice(first: str, then: str, **change: str) -> dict[str, Any]:
    admin = _filed(FARM_FULL, FARM_FULL_MAP)
    _order(admin, f"[박말순] [오전 9:00] {first}", 0, link="XL1", **change)
    _order(admin, f"[박말순] [오전 9:05] {then}", 5, link="XL1")
    return _by_id(_download(admin), "주문번호")["XL1"]


def test_a_second_change_keeps_the_first_one() -> None:
    line = _changed_twice("고토 8포로 변경해주세요", "고토 9포로 변경", delivery_date="2026-04-20")

    assert (line["수량"], line["배송일"]) == (9, datetime(2026, 4, 20))
    assert line["비고"].count("변경(") == 2


def test_a_cancel_after_a_change_keeps_the_change() -> None:
    line = _changed_twice("고토 8포로 변경해주세요", "8포 취소해주세요")

    assert (line["구분"], line["수량"]) == ("취소", 8)
    assert "변경(" in line["비고"] and "취소(" in line["비고"]


def test_a_cancelled_order_is_not_offered_for_a_change() -> None:
    admin = _filed(FARM_FULL, FARM_FULL_MAP)
    _order(admin, "[박말순] [오전 9:00] 4포 취소해주세요", link="XL1")
    message = _paste(admin, "[박말순] [오전 9:05] 고토 8포로 변경해주세요", timedelta(minutes=5))
    with with_tenant(admin.tenant):
        data = dict(flows.of(message).confirm_form(message).lists())
    assert data["link"] == []

    # 취소 전에 연 화면이 그 주문을 골라 보내도 되살리지 않는다
    r = admin.client.post(admin.url(f"m/{message.pk}/"), data | {"link": ["XL1"]})
    assert r.status_code == 400 and "바꿀 기존 주문" in r.content.decode()


def test_the_same_order_after_a_cancel_is_not_a_duplicate() -> None:
    admin = _filed(FARM_FULL, FARM_FULL_MAP)
    _order(admin, "[박말순] [오전 9:00] 4포 취소해주세요", link="XL1")

    assert _order(admin, "[박말순] [오전 9:05] 고토 4포", 5) != "XL1"


def test_order_tab_without_an_id_column_gets_one_after_the_mapped_columns() -> None:
    """둘째 사용 예(사무용품): 주문 탭에 코드 열이 없고 코드가 숫자다."""
    admin = _filed(OFFICE_BOOK, OFFICE_MAP)
    ref = _order(admin, "[문구점] [오전 9:00] 볼펜 20EA")

    rows = _download(admin)
    assert rows[0] == ["접수일", "업체코드", "품번", "수량", "단위", "납품일", "id", "구분"]
    assert rows[1][1:5] == ["1001", "2001", 20, "EA"]
    assert rows[1][6:] == [ref, "새 줄"]


def test_without_anything_waiting_there_is_no_download() -> None:
    admin = _filed(FARM_BOOK, FARM_MAP)
    r = admin.client.get(admin.url(EXPORT))
    assert (r.status_code, r["Location"]) == (303, admin.url("w/orders/writes/"))
    assert EXPORT not in admin.client.get(admin.url("writes/")).content.decode()


def test_download_and_close_stay_inside_the_tenant() -> None:
    admin = _filed(FARM_FULL, FARM_FULL_MAP)
    ref = _order(admin, "[박말순] [오전 9:00] 고토 6포")
    with with_tenant(admin.tenant), use_clock(FixedClock(T0)):
        prices.set_price("XL1", 13000)
    message_ids, job_ids = _asked(admin)
    assert (len(message_ids), len(job_ids)) == (1, 1)

    other = seat("bravo")
    assert other.client.get(other.url(EXPORT)).status_code == 303
    assert_isolated(other, ["writes/", "writes/?close=1"], [ref, *message_ids, *job_ids])
    other.client.post(other.url(CLOSE), {"sure": "1", "m": message_ids, "j": job_ids})
    assert_closed(other, admin, [EXPORT])
    assert _asked(admin) == (message_ids, job_ids)


def test_closing_needs_the_confirmation_step() -> None:
    admin = _filed(FARM_BOOK, FARM_MAP)
    _order(admin, "[박말순] [오전 9:00] 고토 6포")
    page = admin.client.get(admin.url("writes/")).content.decode()
    assert "?close=1" in page and EXPORT in page and 'role="alertdialog"' not in page
    asked = admin.client.get(admin.url("writes/?close=1")).content.decode()
    assert 'role="alertdialog"' in asked and "되돌릴 수 없" in asked and 'name="sure"' in asked

    message_ids, _ = _asked(admin)
    assert admin.client.post(admin.url(CLOSE), {"m": message_ids}).status_code == 400
    assert admin.client.post(admin.url(CLOSE), {"sure": "1"}).status_code == 400
    with with_tenant(admin.tenant):
        assert Write.objects.get().status == "waiting"


def test_closing_many_closes_writes_and_price_jobs_at_once() -> None:
    admin = _filed(FARM_FULL, FARM_FULL_MAP)
    _order(admin, "[박말순] [오전 9:00] 고토 6포")
    _order(admin, "[박말순] [오전 9:05] 고토 7포", 5)
    with with_tenant(admin.tenant), use_clock(FixedClock(T0)):
        prices.set_price("XL1", 13000)

    _close(admin)

    with with_tenant(admin.tenant):
        assert [w.status for w in Write.objects.all()] == ["manual", "manual"]
        assert {j.status for j in Job.objects.filter(kind=Job.Kind.WRITE)} == {"closed"}
        closed = LedgerEntry.objects.filter(action=LedgerEntry.Action.WRITE_MANUAL)
        assert closed.count() == 3
        assert "XL1" not in [i.id for i in prices.items()]  # 손으로 넣은 단가는 다시 묻지 않는다
    assert _asked(admin) == ([], [])


def test_a_write_the_helper_is_writing_is_left_open() -> None:
    admin = _filed(FARM_BOOK, FARM_MAP)
    _order(admin, "[박말순] [오전 9:00] 고토 6포")
    _order(admin, "[박말순] [오전 9:05] 고토 7포", 5)
    message_ids, _ = _asked(admin)
    with with_tenant(admin.tenant):
        first = Write.objects.select_related("job").get(message_id=message_ids[0])
        assert first.job is not None
        with use_clock(FixedClock(T0 + timedelta(hours=1))):
            Job.objects.filter(pk=first.job.pk).update(status="writing")
    with use_clock(FixedClock(T0 + timedelta(hours=1))):
        r = admin.client.post(admin.url(CLOSE), {"sure": "1", "m": message_ids}, follow=True)
    assert "쓰는 중" in r.content.decode()
    with with_tenant(admin.tenant):
        assert sorted(w.status for w in Write.objects.all()) == ["manual", "waiting"]


def test_hand_closed_new_line_stays_until_a_copy_shows_its_id() -> None:
    admin = _filed(FARM_BOOK, FARM_MAP)
    ref = _order(admin, "[박말순] [오전 9:00] 고토 6포")
    _close(admin)

    assert ref in _ledger(admin)
    line = _board(admin)[ref]
    assert (line.unwritten, line.pending) == (False, False)
    again = _paste(admin, "[박말순] [오전 9:30] 고토 6포", timedelta(minutes=90))
    assert "장부에 같은 주문" in admin.client.get(admin.url(f"?m={again.id}")).content.decode()

    pasted = [ref, datetime(2026, 4, 14), "C1", "F03", 6, "포", datetime(2026, 4, 15)]
    book = FARM_BOOK | {"주문": [*FARM_BOOK["주문"], pasted]}
    with use_clock(FixedClock(T0 + timedelta(hours=2))):
        assert send(admin, "장부.xlsx", xlsx(book)).status_code == 302
    assert sorted(_ledger(admin)) == sorted(["XL1", ref])
    assert _ledger(admin)[ref].qty == 6


def test_hand_closed_change_and_cancel_lie_over_the_older_copy() -> None:
    admin = _filed(FARM_BOOK, FARM_MAP)
    _order(admin, "[박말순] [오전 9:00] 고토 8포로 변경해주세요", link="XL1")
    _close(admin)
    line = _board(admin)["XL1"]
    assert (line.row["qty"], line.pending) == ("8포", True)

    _order(admin, "[박말순] [오전 9:10] 8포 취소해주세요", 70, link="XL1")
    _close(admin, timedelta(hours=2))
    assert "XL1" not in _board(admin)


def test_closed_price_is_asked_again_when_a_newer_copy_still_lacks_it() -> None:
    admin = _filed(FARM_FULL, FARM_FULL_MAP)
    with with_tenant(admin.tenant), use_clock(FixedClock(T0)):
        prices.set_price("XL1", 13000)
    _close(admin)
    with with_tenant(admin.tenant):
        assert prices.items() == []

    book = FARM_FULL | {"주문": [FARM_FULL["주문"][0], [*FARM_FULL["주문"][1][:-1], "새 메모"]]}
    book["주문"][1][4] = 5  # 사본이 바뀌어야 새로 받는다
    with use_clock(FixedClock(T0 + timedelta(hours=2))):
        assert send(admin, "장부.xlsx", xlsx(book)).status_code == 302
    with with_tenant(admin.tenant):
        assert [i.id for i in prices.items()] == ["XL1"]


def test_lines_closed_with_a_helper_that_never_copied_the_sheet_stay() -> None:
    """도우미를 깔기만 하고 그 시트 사본이 안 온 동안(다시 확인 전·시험 설치) 닫은 주문."""
    admin = _filed(FARM_BOOK, FARM_MAP)
    ref = _order(admin, "[박말순] [오전 9:00] 고토 6포")
    with with_tenant(admin.tenant):
        Helper.objects.create(client_id="h", seen_at=T0)
    _close(admin)

    assert ref in _ledger(admin)
    assert ref in _board(admin)


def test_lines_closed_while_the_helper_copies_the_sheet_leave_the_app_ledger() -> None:
    """도우미 사본이 오는 시트는 손으로 친 엑셀 줄에 도우미가 새 id 를 채운다 — 앱 줄은 뺀다."""
    admin = _filed(FARM_BOOK, FARM_MAP)
    ref = _order(admin, "[박말순] [오전 9:00] 고토 6포")
    values = {"customer_code": "C1", "code": "F03", "qty": 4}
    with with_tenant(admin.tenant), use_clock(FixedClock(T0)):
        Helper.objects.create(client_id="h", seen_at=T0)
        snapshots.receive("orders", "h1", [{"row": 2, "id": "XL1", "values": values}])
    _close(admin)
    assert ref not in _ledger(admin)
    with with_tenant(admin.tenant):
        assert OrderLine.objects.filter(ref=ref).exists()
        assert writes.manual_lines() == {ref}
        assert jobs.claim() == []


def _screen(who: Seat) -> tuple[int, int, int, int]:
    """쓰기 상태 화면의 (대기 수, 닫힘 수, 메뉴 수, 「대기」 줄 수)."""
    with use_clock(FixedClock(T0 + timedelta(hours=2))):
        response = who.client.get(who.url("writes/"))
    context = response.context
    stats = {label: n for label, _, n in context["stats"]}
    [menu] = [i.count for group in context["nav"] for i in group.items if i.key == "writes"]
    listed = response.content.decode().count(">대기</span>")
    return stats["대기"], stats["닫힘"], menu, listed


def test_price_after_hand_closing_is_counted_and_closable_from_its_row() -> None:
    """손으로 닫은 줄에 단가를 넣으면 생기는 단가 일감도 목록·수·메뉴가 같이 센다(#317)."""
    admin = _filed(FARM_FULL, FARM_FULL_MAP)
    ref = _order(admin, "[박말순] [오전 9:00] 고토 6포")
    _close(admin)
    with with_tenant(admin.tenant), use_clock(FixedClock(T0 + timedelta(hours=1, minutes=1))):
        prices.set_price(ref, 13000)
    assert _screen(admin) == (1, 1, 1, 1)

    _, [job_id] = _asked(admin)
    page = admin.client.get(admin.url("writes/")).content.decode()
    assert f'href="?close=1&amp;job={job_id}"' in page or f"?close=1&job={job_id}" in page
    one = admin.client.get(admin.url(f"writes/?close=1&job={job_id}")).context["closing"]
    assert (one.writes, [x.id for x in one.jobs]) == ([], [job_id])

    with use_clock(FixedClock(T0 + timedelta(hours=1, minutes=2))):
        r = admin.client.post(admin.url(CLOSE), {"sure": "1", "j": [job_id]})
    assert r.status_code == 303
    assert _screen(admin) == (0, 2, 0, 0)


def test_price_typed_before_the_helper_connected_is_offered_again() -> None:
    """파일 때 넣은 단가가 단가 열 없는 도우미 맞춤으로 쓰이면, 다시 물을 때 채워 둔다(#332)."""
    admin = _filed(FARM_BOOK, FARM_MAP)
    ref = _order(admin, "[박말순] [오전 9:00] 고토 6포")
    with use_clock(FixedClock(T0 + timedelta(minutes=5))):
        typed = {"id": ref, "price": "8000"}
        assert admin.client.post(admin.url("prices/"), typed).status_code == 303
    # 도우미를 이어 단가 열 없는 맞춤으로 쓰고 사본을 보낸다
    row = {"received_at": "2026-04-14", "customer_code": "C1", "code": "F03", "qty": 6}
    with with_tenant(admin.tenant), use_clock(FixedClock(T0 + timedelta(hours=1))):
        Helper.objects.create(client_id="h", seen_at=T0)
        jobs.restamp()
        [job] = jobs.claim()
        assert "price" not in job.payload["map"]["columns"]
        jobs.begin(str(job.pk), job.attempts)
        jobs.report(str(job.pk), job.attempts, "done", {})
        snapshots.receive("orders", "h1", [{"row": 2, "id": ref, "values": row}])
    with with_tenant(admin.tenant):  # 단가 열을 맞춘 뒤에야 넣는 칸이 보인다
        ColumnMap.objects.create(
            kind="orders", column="H", model_field="price", source="admin", confirmed_at=T0
        )
    with use_clock(FixedClock(T0 + timedelta(hours=2))):
        page = admin.client.get(admin.url("prices/")).content.decode()
    assert f'name="id" value="{ref}"' in page
    assert 'inputmode="numeric" required value="8000"' in page


def test_close_boxes_say_to_download_first_and_link_to_it() -> None:
    """닫은 줄은 내려받을 수 없다 — 닫기 전에 알리고 그 자리에서 받는다(#334)."""
    admin = _filed(FARM_BOOK, FARM_MAP)
    _order(admin, "[박말순] [오전 9:00] 고토 6포")
    with use_clock(FixedClock(T0 + timedelta(hours=1))):
        many = admin.client.get(admin.url("writes/?close=1")).content.decode()
        [message_id] = _asked(admin)[0]
        one = admin.client.get(admin.url(f"writes/?ask={message_id}")).content.decode()
    for page in (many, one):
        box = page.split('role="alertdialog"', 1)[1].split("</form>", 1)[0]
        assert "내려받을 수 없습니다" in box
        assert f'href="/{admin.url(EXPORT).lstrip("/")}"' in box
