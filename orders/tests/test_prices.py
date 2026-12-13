"""단가 확인: 줄마다 거래처·품목·수량·단가가 보이고 그 자리에서 단가를 넣는다(#30)."""

import re
from datetime import timedelta

import pytest
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant

from accounts.testing import Seat
from axhelper.excel import FakeExcel, SheetMap
from axhelper.loop import Helper
from connector.fake_helper import LocalServer
from connector.models import ColumnMap, Job
from connector.testing import bind
from orders.models import OrderLine
from orders.tests.test_hints import SHEET_ROW, T0, _confirm, _load, _paste, _sheet

pytestmark = pytest.mark.usefixtures("recorded_drafts")

ORDERS = SheetMap(
    tab="주문장부",
    id_col="A",
    columns={"received_at": "B", "customer_code": "C", "customer_name": "D", "code": "E",
             "qty": "F", "unit": "G", "price": "H"},
)  # fmt: skip


def _load_orders(seat: Seat) -> None:
    """도우미가 쓰는 열 그대로 맞춤을 먼저 둔다 — 맞춤이 도우미 설정 값을 덮는다."""
    bind(seat.tenant, {"orders": ORDERS})
    _load(seat)


def _excel() -> FakeExcel:
    row = {"A": "XL1", "B": "2026-04-13", "C": "C001", "D": "박말순", "E": "F03", "F": 4, "G": "포"}
    return FakeExcel({"주문장부": {1: {"A": "id"}, 2: row}})


def test_excel_row_shows_values_and_takes_a_price(two_tenants: tuple[Seat, Seat]) -> None:
    a, b = two_tenants
    _load_orders(a)
    excel = _excel()
    helper = Helper(LocalServer(a.tenant), excel, {"orders": ORDERS})
    with use_clock(FixedClock(T0)):
        helper.send_snapshots()

    page = a.client.get(a.url("prices/")).content.decode()
    assert "<strong>박말순</strong> · 흙살이 가축분퇴비" in page
    assert "4포 · 단가 없음" in page and "· · 입력 ?" not in page
    assert 'aria-label="박말순 흙살이 가축분퇴비' in page  # 단가 칸

    assert b.client.post(b.url("prices/"), {"id": "XL1", "price": "9"}).status_code == 409
    assert a.client.post(a.url("prices/"), {"id": "XL1", "price": "만원"}).status_code == 400
    assert a.client.post(a.url("prices/"), {"id": "XL1", "price": "12,000"}).status_code == 303
    page = a.client.get(a.url("prices/")).content.decode()
    assert '단가 12000원 <span class="ax-muted">엑셀로 보내는 중' in page

    with use_clock(FixedClock(T0 + timedelta(minutes=1))):
        assert helper.tick() == 1
    assert excel.book["주문장부"][2]["H"] == 12000  # 그 줄의 단가 칸만
    assert excel.book["주문장부"][2]["F"] == 4
    assert "단가가 빈 주문이 없습니다." in a.client.get(a.url("prices/")).content.decode()


def test_price_is_refused_when_the_helper_has_no_price_column(
    two_tenants: tuple[Seat, Seat],
) -> None:
    a, _ = two_tenants
    unpriced = SheetMap(
        tab=ORDERS.tab,
        id_col="A",
        columns={k: v for k, v in ORDERS.columns.items() if k != "price"},
    )
    bind(a.tenant, {"orders": unpriced})
    _load(a)
    excel = _excel()
    helper = Helper(LocalServer(a.tenant), excel, {"orders": unpriced})
    with use_clock(FixedClock(T0)):
        helper.send_snapshots()
        helper.tick()

    r = a.client.post(a.url("prices/"), {"id": "XL1", "price": "12000"})
    assert r.status_code == 409
    page = r.content.decode()
    assert "「주문」 탭에 단가 열을 맞춰야" in page
    assert "settings/ledger-map/" in page and "단가 넣기</button>" not in page
    with with_tenant(a.tenant):
        assert not Job.objects.filter(kind=Job.Kind.WRITE).exists()


def test_unwritten_order_gets_price_into_its_pending_write(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    _load_orders(a)
    m = _paste(a, "[선우길] [오전 5:50] 상토 삼십포")
    assert _confirm(a, m, timedelta(seconds=10)) == 303
    with with_tenant(a.tenant):
        ref = OrderLine.objects.get().ref
    assert "단가 없음" in a.client.get(a.url("prices/")).content.decode()

    assert a.client.post(a.url("prices/"), {"id": ref, "price": "8000"}).status_code == 303
    with with_tenant(a.tenant):
        assert OrderLine.objects.get().price == 8000
        (job,) = Job.objects.filter(kind=Job.Kind.WRITE)
    assert job.payload["lines"][0]["cells"]["price"] == 8000
    assert "단가가 빈 주문이 없습니다." in a.client.get(a.url("prices/")).content.decode()


def test_price_job_never_appends_a_row_missing_from_excel(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    _load_orders(a)
    excel = _excel()
    helper = Helper(LocalServer(a.tenant), excel, {"orders": ORDERS})
    with use_clock(FixedClock(T0)):
        helper.send_snapshots()
    assert a.client.post(a.url("prices/"), {"id": "XL1", "price": "12000"}).status_code == 303
    del excel.book["주문장부"][2]  # 단가를 보내는 사이 사람이 엑셀에서 그 줄을 지웠다

    with use_clock(FixedClock(T0 + timedelta(minutes=1))):
        assert helper.tick() == 1
    assert list(excel.book["주문장부"]) == [1]  # 새 줄을 덧붙이지 않는다
    with with_tenant(a.tenant):
        (job,) = Job.objects.filter(kind=Job.Kind.WRITE)
    assert (job.status, job.result) == ("mismatch", {"missing": ["XL1"]})
    page = a.client.get(a.url("prices/")).content.decode()
    listed = page.split('aria-label="엑셀에 못 쓴 단가"', 1)[1].split("</ul>", 1)[0]
    assert "박말순 · " in listed and "12000원" in listed and "XL1" not in listed


def test_price_for_row_deleted_from_excel_stays_as_mismatch(
    two_tenants: tuple[Seat, Seat],
) -> None:
    """엑셀에서 지워진 확인 주문 줄에 넣은 단가: 앱엔 저장, 「엑셀에 줄 없음」으로 남는다(#97)."""
    a, _ = two_tenants
    _load_orders(a)
    excel = FakeExcel({"주문장부": {1: {"A": "id"}}})
    helper = Helper(LocalServer(a.tenant), excel, {"orders": ORDERS})
    m = _paste(a, "[선우길] [오전 5:50] 상토 삼십포")
    assert _confirm(a, m, timedelta(seconds=10)) == 303
    with use_clock(FixedClock(T0 + timedelta(minutes=1))):
        assert helper.tick() == 1  # 엑셀에 썼다
    (row,) = [n for n in excel.book["주문장부"] if n != 1]
    del excel.book["주문장부"][row]  # 사람이 엑셀에서 그 줄을 지웠다
    with use_clock(FixedClock(T0 + timedelta(minutes=2))):
        helper.send_snapshots()
    with with_tenant(a.tenant):
        ref = OrderLine.objects.get().ref
    assert "단가 없음" in a.client.get(a.url("prices/")).content.decode()

    assert a.client.post(a.url("prices/"), {"id": ref, "price": "8000"}).status_code == 303
    with with_tenant(a.tenant):
        assert OrderLine.objects.get().price == 8000
    page = a.client.get(a.url("prices/")).content.decode()
    assert '단가 8000원 <span class="ax-muted">엑셀로 보내는 중' in page  # 조용히 사라지지 않는다

    with use_clock(FixedClock(T0 + timedelta(minutes=3))):
        assert helper.tick() == 1
    assert row not in excel.book["주문장부"]  # 새 줄을 덧붙이지 않는다
    page = a.client.get(a.url("prices/")).content.decode()
    listed = page.split('aria-label="엑셀에 못 쓴 단가"', 1)[1].split("</ul>", 1)[0]
    assert "선우길 · " in listed and "8000원" in listed


def test_price_keeps_update_only_on_open_change_write(two_tenants: tuple[Seat, Seat]) -> None:
    """열린 변경 일감의 줄을 새 단가로 갈아 끼워도 「있는 줄만」 표시는 남는다(#109)."""
    a, _ = two_tenants
    _load_orders(a)
    _sheet(a, ("XL1", SHEET_ROW))
    m = _paste(a, "[박말순] [오전 9:00] 가축분퇴비 세포로 바꿔줘요")
    assert m.draft["kind"] == "change"
    assert _confirm(a, m, timedelta(seconds=10)) == 303
    with with_tenant(a.tenant):
        (job,) = Job.objects.filter(kind=Job.Kind.WRITE)
    assert job.payload["lines"][0]["update_only"] is True

    assert a.client.post(a.url("prices/"), {"id": "XL1", "price": "9000"}).status_code == 303
    with with_tenant(a.tenant):
        job.refresh_from_db()
    (line,) = job.payload["lines"]
    assert line["update_only"] is True
    assert line["cells"]["price"] == 9000


def _unpriced_map() -> SheetMap:
    columns = {k: v for k, v in ORDERS.columns.items() if k != "price"}
    return SheetMap(tab=ORDERS.tab, id_col="A", columns=columns)


def test_price_is_written_after_an_order_write_that_lacks_the_price_column(
    two_tenants: tuple[Seat, Seat],
) -> None:
    """확인 때는 단가 열이 없었고 그 뒤에 맞췄다 — 옛 맞춤을 실은 일감에 합치지 않는다(#332)."""
    a, _ = two_tenants
    bind(a.tenant, {"orders": _unpriced_map()})
    _load(a)
    m = _paste(a, "[선우길] [오전 5:50] 상토 삼십포")
    assert _confirm(a, m, timedelta(seconds=10)) == 303
    with with_tenant(a.tenant):
        ref = OrderLine.objects.get().ref
        ColumnMap.objects.create(
            kind="orders", column="H", model_field="price", source="admin", confirmed_at=T0
        )

    with use_clock(FixedClock(T0 + timedelta(minutes=1))):
        assert a.client.post(a.url("prices/"), {"id": ref, "price": "8000"}).status_code == 303

    excel = _excel()
    helper = Helper(LocalServer(a.tenant), excel, {"orders": ORDERS})
    with use_clock(FixedClock(T0 + timedelta(minutes=2))):
        assert helper.tick() == 2  # 주문 일감, 그 뒤 단가 일감
    (row,) = [r for r in excel.book["주문장부"].values() if r.get("A") == ref]
    assert row["H"] == 8000


def _price_rows(page: str) -> list[tuple[str, str]]:
    """단가 확인 줄마다 (줄 글, 단가 칸 태그)."""
    rows = page.split('aria-label="단가 빈 주문">', 1)[1].split("</ul>", 1)[0].split("</li>")[:-1]
    return [(row, row.split('name="price"', 1)[1].split(">", 1)[0]) for row in rows]


def test_price_rows_show_the_list_price_and_prefill_it(two_tenants: tuple[Seat, Seat]) -> None:
    """단가표에 있는 품목은 참고 단가가 보이고 칸이 미리 찬다. 없는 품목은 빈 칸(#316)."""
    a, _ = two_tenants
    _load_orders(a)
    _sheet(a, ("XL1", SHEET_ROW), ("XL2", SHEET_ROW | {"code": "ZZ9"}))

    (listed, box), (unlisted, blank) = _price_rows(a.client.get(a.url("prices/")).content.decode())
    assert '단가(참고) <span class="ax-mono">5500</span>원' in listed and 'value="5500"' in box
    assert "단가(참고)" not in unlisted and "value=" not in blank


def test_taking_a_price_says_so_and_moves_to_the_next_row(two_tenants: tuple[Seat, Seat]) -> None:
    """넣은 결과를 알리고 초점은 다음 빈 줄, 없으면 목록 제목(#318)."""
    a, _ = two_tenants
    _load_orders(a)
    _sheet(a, ("XL1", SHEET_ROW), ("XL2", SHEET_ROW | {"code": "M05"}))

    def take(line_id: str) -> tuple[str, str]:
        form = {"id": line_id, "price": "12,000"}
        r = a.client.post(a.url("prices/"), form, follow=True)
        [spot] = re.findall(r"<(?:h1|input) id=\"([^\"]+)\"[^>]* data-focus", r.content.decode())
        return r.context["toast"]["text"], spot

    assert take("XL1") == ("박말순 · 흙살이 가축분퇴비 20kg 단가 12,000원 넣음", "price-XL2")
    assert take("XL2") == ("박말순 · 원예용 상토 50L 단가 12,000원 넣음", "p-h")
