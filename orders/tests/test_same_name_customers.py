"""동명 거래처 표시 규칙 하나(#404·#302·#304): 구분 값은 동명 구분 역할의 칸, 역할이 없으면
동명일 때만 주소. 정해지기 전 제목은 이름만."""

from datetime import date, timedelta
from typing import Any

import pytest
from sandcorp_kit.core.clock import FixedClock, now, use_clock
from sandcorp_kit.core.context import with_tenant

from accounts.testing import Seat
from connector.models import Job
from connector.testing import bind_all
from intake import flows, retention
from intake import services as intake_services
from intake.models import Handoff, LedgerEntry, Message, Paste, PrintMark, Printout
from orders import ai, dispatch, reference
from orders import parser as P
from orders.flow import OrderFlow
from orders.models import Customer, OrderLine
from orders.tests import test_confirm_box as box
from orders.tests.test_hints import SHEET_ROW, T0, _confirm, _paste, _sheet
from orders.tests.test_prices import _load_orders

pytestmark = pytest.mark.usefixtures("old_drafts")

CUSTOMERS: list[dict[str, Any]] = [
    {"code": "A1", "name": "김영수", "phone": "010-0000-0001", "address": "가람면 1길"},
    {"code": "A2", "name": "김영수", "phone": "010-0000-0002", "address": "청계면 2길"},
    {"code": "B1", "name": "박말순", "phone": "010-0000-0003", "address": "솔내읍 3길"},
]


def _ref(customers: list[dict[str, Any]] = CUSTOMERS, **roles: str) -> P.Reference:
    return P.reference_from_dict({"customers": customers, "products": [], "roles": roles})


def _labels(ref: P.Reference) -> list[str]:
    return [P.customer_label(ref, c) for c in ref.customers]


def test_without_a_role_same_names_are_told_apart_by_address() -> None:
    assert _labels(_ref()) == [
        "김영수 · 가람면 1길 · 010-0000-0001",
        "김영수 · 청계면 2길 · 010-0000-0002",
        "박말순 · 010-0000-0003",  # 동명이 없으면 지금과 같다
    ]


def test_with_a_role_its_value_is_used() -> None:
    rows = [c | {"extra": {"마을": f"마을{i}"}} for i, c in enumerate(CUSTOMERS)]
    assert _labels(_ref(rows, twin="마을"))[0] == "김영수 · 마을0 · 010-0000-0001"
    # 역할이 있으면 값이 비어도 주소로 바꿔 넣지 않는다
    assert _labels(_ref(twin="마을"))[0] == "김영수 · 010-0000-0001"


def test_the_choose_reason_names_what_tells_them_apart() -> None:
    pick = P.resolve_customer(_ref(), "김영수")
    assert (pick.reason, pick.warn) == ("「김영수」 동명 2곳 — 주소·전화로 고르세요", "")
    same = [c | {"address": "가람면 1길"} for c in CUSTOMERS]
    assert P.resolve_customer(_ref(same), "김영수").warn == "후보끼리 주소가 같음 — 전화번호로 구분"
    bare = [c | {"address": ""} for c in CUSTOMERS]
    assert P.resolve_customer(_ref(bare), "김영수").reason.endswith("— 전화로 고르세요")


def test_ledger_rows_tell_same_names_apart_and_keep_other_names_bare() -> None:
    ref = _ref()
    rows = [
        P.Row(id=c, received_at="2026-04-14", customer_code=c, customer_name=n, qty=1)
        for c, n in (("A2", "김영수"), ("B1", "박말순"))
    ]
    assert [P.row_customer_label(ref, r) for r in rows] == [
        "김영수 · 청계면 2길 · 010-0000-0002",
        "박말순",
    ]
    assert "김영수 · 청계면 2길 · 010-0000-0002 · " in P.row_summary(ref, rows[0])


def test_the_address_does_not_change_which_customers_the_ai_is_offered() -> None:
    ref = _ref()
    draft = P.parse(ref, "청계면 2길로 상토 10포", today="2026-04-14")
    assert ai.shortlist(ref, draft, ["customer"]).customers == []


def _title(who: Seat, m: Message) -> str:
    """화면 목록·Slack 카드가 함께 쓰는 거래처 제목."""
    with with_tenant(who.tenant):
        found = Message.objects.get(pk=m.pk)
        return OrderFlow().customer(flows.Card(found, found.draft))


def test_the_title_has_no_address_or_phone_until_one_is_chosen(
    two_tenants: tuple[Seat, Seat],
) -> None:
    a, _ = two_tenants
    box._load(a)  # 「김영수」 둘(C011·C012)
    with with_tenant(a.tenant):
        Customer.objects.filter(code="C012").update(address="청계면 2길")
    assert a.client.post(a.url(), {"text": "[김영수] [오전 9:00] 상토 10포"}).status_code == 303
    (m,) = box._messages(a)
    assert _title(a, m) == "김영수"
    page = a.client.get(a.url()).content.decode()
    assert 'aria-label="1번 김영수, ' in page

    assert a.client.post(a.url(f"m/{m.pk}/"), box._form(m, customer="C012")).status_code == 303
    assert _title(a, m) == "김영수 · 청계면 2길 · 010-0000-1012"


def test_a_long_reason_is_cut_to_the_column(two_tenants: tuple[Seat, Seat]) -> None:
    """넘길 일의 까닭은 중복 의심 글이 이어 붙어 길어질 수 있다."""
    a, _ = two_tenants
    box._load(a)
    a.client.post(a.url(), {"text": "[선우길] [오전 9:00] 상토 10포"})
    (m,) = box._messages(a)
    with with_tenant(a.tenant):
        note = flows.HandoffNote("배차", "김영수", "글", "가" * 600)
        intake_services._hand_off(m, note, name="", at=now())
        assert len(Handoff.objects.get().reason) == 500


def _listed(who: Seat) -> str:
    page = who.client.get(who.url("prices/")).content.decode()
    return page.split('aria-label="엑셀에 못 쓴 단가"', 1)[1].split("</ul>", 1)[0]


def test_stored_text_has_the_name_only_and_the_screens_still_tell_them_apart(
    two_tenants: tuple[Seat, Seat],
) -> None:
    """원장·넘길 일 까닭·단가 일감은 보관 기한 뒤에도 남는다 — 주소·전화를 싣지 않는다."""
    a, _ = two_tenants
    _load_orders(a)  # 「김영수」 둘(C011·C012)
    with with_tenant(a.tenant):
        Customer.objects.filter(code="C012").update(address="청계면 2길")
    _sheet(a, ("XL1", SHEET_ROW | {"customer_code": "C012", "customer_name": "김영수"}))

    m = _paste(a, "[김영수] [오전 9:00] 상토 10포")
    assert _confirm(a, m, timedelta(seconds=10), customer="C012") == 303
    with with_tenant(a.tenant):
        ref = OrderLine.objects.get().ref
        PrintMark.objects.create(item_id=ref, printed_at=T0)  # 인쇄한 주문을 취소 → 배차에 넘김
    cancel = _paste(a, "[김영수] [오전 9:05] 상토 취소해주세요", timedelta(minutes=5))
    assert _confirm(a, cancel, timedelta(minutes=6), customer="C012", link=ref) == 303
    assert a.client.post(a.url("prices/"), {"id": "XL1", "price": "9000"}).status_code == 303

    label = "김영수 · 청계면 2길 · 010-0000-1012 · "
    assert label in a.client.get(a.url("writes/")).content.decode()  # 보내는 중인 단가
    with with_tenant(a.tenant):
        job = Job.objects.get(payload__purpose="price")
        job.status, job.result = Job.Status.MISMATCH, {"missing": ["XL1"]}
        job.save(update_fields=["status", "result"])
    assert label in _listed(a)

    with with_tenant(a.tenant), use_clock(FixedClock(T0 + timedelta(days=91))):
        Paste.objects.update(source=Paste.Source.MAIL)
        assert retention.purge().pastes == 2
        handoff = Handoff.objects.get(to="배차")
        assert handoff.customer == "" and "김영수 · " in handoff.reason
        done = [e.data.get("done") for e in LedgerEntry.objects.filter(action="confirmed")]
        kept = str(
            [
                list(LedgerEntry.objects.values_list("data", flat=True)),
                list(Handoff.objects.values_list("customer", "reason", "text")),
                list(Job.objects.values_list("payload", flat=True)),
            ]
        )
    assert len(done) == 2 and all("김영수" in str(lines) for lines in done)
    assert "청계면" not in kept and "010-0000-1012" not in kept


def _board_row(code: str, name: str) -> P.Row:
    return P.Row(
        id=code,
        received_at="2026-04-14",
        customer_code=code,
        customer_name=name,
        qty=1,
        delivery_date="2026-04-15",
    )


@pytest.mark.parametrize(
    ("change", "apart"),
    [
        ({}, [" · 가람면 1길 · 010-0000-0001", " · 청계면 2길 · 010-0000-0002"]),
        # 전화가 같거나 비면 확인 화면처럼 주소가 가른다
        (
            {"phone": "010-0000-0009"},
            [" · 가람면 1길 · 010-0000-0009", " · 청계면 2길 · 010-0000-0009"],
        ),
        ({"phone": ""}, [" · 가람면 1길", " · 청계면 2길"]),
        # 확인 화면 표시가 똑같아지면 거래처 코드
        ({"phone": "", "address": ""}, [" · A1", " · A2"]),
        (
            {"phone": "010-0000-0009", "address": ""},
            [" · 010-0000-0009 · A1", " · 010-0000-0009 · A2"],
        ),
    ],
)
def test_board_rows_tell_same_names_apart(change: dict[str, str], apart: list[str]) -> None:
    ref = _ref([c | change if c["name"] == "김영수" else c for c in CUSTOMERS])
    rows = [_board_row(c.code, c.name) for c in ref.customers]
    got = {x["id"]: x["apart"] for x in P.dispatch_rows(ref, rows, "2026-04-15")}
    assert got == {"A1": apart[0], "A2": apart[1], "B1": ""}


def test_board_and_printout_tell_which_of_two_same_names(two_tenants: tuple[Seat, Seat]) -> None:
    """둘 중 하나만 그날 실려도 가린다(#424). 이름이 하나뿐인 줄은 전과 같다."""
    a, _ = two_tenants
    bind_all(a.tenant, "orders")
    row = SHEET_ROW | {"delivery_date": "2026-04-15", "seq": "오전"}
    with with_tenant(a.tenant):
        reference.replace({"customers": CUSTOMERS, "products": []})
    _sheet(
        a,
        ("XL1", row | {"customer_code": "A2", "customer_name": "김영수"}),
        ("XL2", row | {"customer_code": "B1", "customer_name": "박말순"}),
    )
    told = (
        '<strong>김영수</strong><span class="ax-apart"><span class="ax-apart-sep"> · </span>'
        '청계면 2길 · <span style="white-space: nowrap">010-0000-0002</span></span></td>'
    )
    day = "dispatch/?day=2026-04-15&round=오전"
    board = a.client.get(a.url(day)).content.decode()
    assert told in board
    assert 'aria-label="김영수 · 청계면 2길 · 010-0000-0002 ' in board
    assert "<strong>박말순</strong></td>" in board and 'aria-label="박말순 ' in board

    form = {"day": "2026-04-15", "action": "print:오전"}
    sheet = a.client.post(a.url("dispatch/"), form)["Location"]
    page = a.client.get(sheet).content.decode()
    assert (  # 인쇄 모양은 한 줄 그대로
        "<strong>김영수</strong> · 청계면 2길 · "
        '<span style="white-space: nowrap">010-0000-0002</span></td>' in page
    )
    assert '<strong>박말순</strong><div class="ax-mono">010-0000-0003</div></td>' in page


def test_a_printout_saved_before_shows_as_before(two_tenants: tuple[Seat, Seat]) -> None:
    """지난 출력의 줄에는 `apart` 가 없다 — 저장한 구분 값과 전화를 그대로 그린다."""
    a, _ = two_tenants
    old = {"customer": "김영수", "twin": "청계면 2길", "phone": "010-0000-0002"}
    with with_tenant(a.tenant):
        p = Printout.objects.create(
            flow=dispatch.FLOW, day=date(2026, 4, 15), group="오전", at=T0, rows=[old]
        )
    page = a.client.get(a.url(f"dispatch/{p.pk}/")).content.decode()
    assert (
        '<strong>김영수</strong> · 청계면 2길<div class="ax-mono">010-0000-0002</div></td>' in page
    )
