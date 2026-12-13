"""올린 장부 파일에서 사본 만들기: 확인 → 사본, 값 맞추기, 도우미 탭 지키기, id 없는 주문 줄."""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant

from accounts.testing import Seat, assert_isolated, seat
from connector import mapping, snapshots
from connector.models import LedgerFile, SheetBinding, Snapshot, SnapshotRow
from connector.testing import bind_all
from intake.models import Message
from intake.tests.test_ledger_upload import URL, send, xlsx
from orders import reference, services
from orders.ledger import LINK_MANUAL

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.usefixtures("recorded_drafts")]

# 탭 → (종류, 코드 열, {열 글자: 앱 칸})
Choices = dict[str, tuple[str, str, dict[str, str]]]

T0 = datetime(2026, 4, 14, 0, 0, tzinfo=UTC)
DAY = "--------------- 2026년 4월 14일 화요일 ---------------\n"

FARM_BOOK: dict[str, list[list[Any]]] = {
    "거래처": [
        ["거래처 목록"],
        ["거래처코드", "상호", "전화번호"],
        ["C1", "박말순", "010-0000-0000"],
    ],
    "품목": [
        ["품목코드", "품명", "단위", "단가", "다른 이름"],
        ["F03", "석회고토", "포", 12000, "고토, 석회"],
    ],
    "주문": [
        ["주문번호", "접수일", "거래처코드", "품목코드", "수량", "단위", "배송일"],
        ["XL1", datetime(2026, 4, 13), "C1", "F03", 4, "포", datetime(2026, 4, 15)],
    ],
}
FARM_MAP: Choices = {
    "거래처": ("customers", "A", {"B": "name", "C": "phone"}),
    "품목": ("products", "A", {"B": "name", "C": "unit", "D": "price", "E": "aliases"}),
    "주문": (
        "orders",
        "A",
        {
            "B": "received_at",
            "C": "customer_code",
            "D": "code",
            "E": "qty",
            "F": "unit",
            "G": "delivery_date",
        },
    ),
}
# 사무용품: 다른 이름 열이 없고, 주문 탭에 id 열이 없고, 코드가 숫자다.
OFFICE_BOOK: dict[str, list[list[Any]]] = {
    "거래처": [["업체코드", "상호", "담당자"], [1001.0, "문구점", "김"]],
    "품목": [["품번", "품명", "규격", "단위", "납품가"], [2001, "볼펜", "0.5", "EA", 300]],
    "주문": [
        ["접수일", "업체코드", "품번", "수량", "단위", "납품일"],
        [datetime(2026, 4, 13), 1001, 2001, 10, "EA", datetime(2026, 4, 15)],
    ],
}
OFFICE_MAP: Choices = {
    "거래처": ("customers", "A", {"B": "name", "C": "contact"}),
    "품목": ("products", "A", {"B": "name", "C": "spec", "D": "unit", "E": "price"}),
    "주문": (
        "orders",
        "",
        {
            "A": "received_at",
            "B": "customer_code",
            "C": "code",
            "D": "qty",
            "E": "unit",
            "F": "delivery_date",
        },
    ),
}


def confirm(who: Seat, choices: Choices) -> _MonkeyPatchedWSGIResponse:
    """화면에 보인 머리 줄에 `choices` 를 골라 「확인」을 누른다."""
    data = {"action": "confirm"}
    for i, s in enumerate(who.client.get(who.url(URL)).context["sections"]):
        kind, id_col, columns = choices.get(s.header.tab, ("", "", {}))
        data |= {
            f"tab_{i}": s.header.tab,
            f"was_{i}": s.binding.kind if s.binding else "",
            f"sig_{i}": s.sig,
            f"read_{i}": str(s.header.header_row),
            f"row_{i}": str(s.header.header_row),
            f"kind_{i}": kind,
            f"id_{i}": id_col,
        }
        data |= {f"col_{i}_{column}": field for column, field in columns.items()}
    return who.client.post(who.url(URL), data)


def copy(who: Seat, sheet: str) -> list[tuple[str, dict[str, Any]]]:
    """사본의 모든 줄 — id 없는 줄까지."""
    with with_tenant(who.tenant):
        found = SnapshotRow.objects.filter(snapshot__sheet=sheet).order_by("row")
        return list(found.values_list("key", "values"))


def source(who: Seat, sheet: str) -> str:
    with with_tenant(who.tenant):
        return str(Snapshot.objects.get(sheet=sheet).source)


def csv_of(*rows: str) -> bytes:
    return "".join(f"{row}\n" for row in rows).encode()


def filed(book: dict[str, list[list[Any]]], choices: Choices) -> Seat:
    admin = seat("alpha", role="admin")
    assert send(admin, "장부.xlsx", xlsx(book)).status_code == 302
    assert confirm(admin, choices).status_code == 302
    return admin


def test_confirming_the_farm_workbook_makes_copies_of_each_tab() -> None:
    admin = filed(FARM_BOOK, FARM_MAP)
    assert copy(admin, "customers") == [("C1", {"name": "박말순", "phone": "010-0000-0000"})]
    assert copy(admin, "products") == [
        ("F03", {"name": "석회고토", "unit": "포", "price": 12000, "aliases": ["고토", "석회"]})
    ]
    [(key, order)] = copy(admin, "orders")
    assert (key, order["received_at"], order["delivery_date"], order["qty"]) == (
        "XL1",
        "2026-04-13",
        "2026-04-15",
        4,
    )
    with with_tenant(admin.tenant):
        uploaded = LedgerFile.objects.get()
        for snapshot in Snapshot.objects.all():
            assert snapshot.source == Snapshot.Source.FILE
            assert snapshot.uploaded_by == admin.user
            assert snapshot.read_at == uploaded.uploaded_at
        assert [p.code for p in reference.current().products] == ["F03"]
    for path in ("customers/", "customers/C1/", URL):
        page = admin.client.get(admin.url(path)).content.decode()
        assert f"<span data-origin>파일 · {admin.user.email.split('@')[0]} · " in page, path


def test_office_workbook_without_aliases_or_order_ids() -> None:
    admin = filed(OFFICE_BOOK, OFFICE_MAP)
    assert copy(admin, "customers") == [("1001", {"name": "문구점", "contact": "김"})]
    assert copy(admin, "products") == [
        ("2001", {"name": "볼펜", "spec": "0.5", "unit": "EA", "price": 300})
    ]
    assert copy(admin, "orders") == [
        (
            "",
            {
                "received_at": "2026-04-13",
                "customer_code": "1001",
                "code": "2001",
                "qty": 10,
                "unit": "EA",
                "delivery_date": "2026-04-15",
            },
        )
    ]


def test_file_values_are_read_as_numbers_blanks_and_iso_dates() -> None:
    admin = seat("alpha", role="admin")
    send(
        admin,
        "주문.csv",
        csv_of(
            "접수일,업체코드,품번,수량,납품일,단위",
            '2026.4.3,1001.0,2001,"1,200",내일,',
            "2026/04/05,1001,2001,2.5,2026. 4. 7., EA ",
        ),
    )
    choices: Choices = {
        "주문": (
            "orders",
            "",
            {
                "A": "received_at",
                "B": "customer_code",
                "C": "code",
                "D": "qty",
                "E": "delivery_date",
                "F": "unit",
            },
        )
    }
    assert confirm(admin, choices).status_code == 302
    assert [values for _, values in copy(admin, "orders")] == [
        {
            "received_at": "2026-04-03",
            "customer_code": "1001",
            "code": "2001",
            "qty": 1200,
            "delivery_date": "내일",
            "unit": None,
        },
        {
            "received_at": "2026-04-05",
            "customer_code": "1001",
            "code": "2001",
            "qty": 2.5,
            "delivery_date": "2026-04-07",
            "unit": "EA",
        },
    ]


def test_helper_copy_gets_the_same_code_and_alias_fixes() -> None:
    admin = seat("alpha", role="admin")
    bind_all(admin.tenant, "products", "orders")
    product = {"name": "상토", "unit": "포", "aliases": "배양토, 흙\n상토흙,"}
    order = {"received_at": "2026-04-13", "customer_code": 1001.0, "code": "2001.0", "qty": 1}
    with with_tenant(admin.tenant):
        snapshots.receive("products", "d", [{"row": 2, "id": 2001.0, "values": product}])
        snapshots.receive("orders", "d", [{"row": 2, "id": "1001.0", "values": order}])
    [(key, values)] = copy(admin, "products")
    assert (key, values["aliases"]) == ("2001", ["배양토", "흙", "상토흙"])
    [(key, values)] = copy(admin, "orders")
    assert (key, values["customer_code"], values["code"]) == ("1001", "1001", "2001")


@pytest.mark.parametrize(
    ("bad", "error"),
    [
        ("2002,지우개,EA,삼백", "품목: 3번째 줄 단가: 수가 아닌 값 「삼백」"),
        ("2002,지우개,EA,-1", "품목: 3번째 줄 단가: 범위를 벗어난 값 「-1」"),
        (f"{'9' * 70},지우개,EA,1", "품목: 3번째 줄 코드: 64자를 넘는 값"),
    ],
    ids=["not-a-number", "out-of-range", "long-code"],
)
def test_unreadable_row_keeps_that_tabs_copy(bad: str, error: str) -> None:
    admin = seat("alpha", role="admin")
    head = "품번,품명,단위,납품가"
    send(admin, "품목.csv", csv_of(head, "2001,볼펜,EA,300"))
    confirm(admin, {"품목": ("products", "A", {"B": "name", "C": "unit", "D": "price"})})
    before = copy(admin, "products")

    page = send(admin, "품목.csv", csv_of(head, "2001,볼펜,EA,500", bad))
    assert page.status_code == 200
    assert page.context["errors"] == [error]
    assert page.context["error_title"] == "사본을 만들지 못했습니다"
    assert copy(admin, "products") == before


def test_new_file_replaces_copies_except_tabs_whose_header_moved() -> None:
    admin = filed(FARM_BOOK, FARM_MAP)
    products = copy(admin, "products")
    changed = {
        "거래처": [*FARM_BOOK["거래처"][:2], ["C1", "박말순", "010-1111-1111"]],
        "품목": [["품목코드", "상품 이름", "단위", "단가", "다른 이름"], ["F04", "요소", "포"]],
        "주문": FARM_BOOK["주문"],
    }
    assert send(admin, "장부.xlsx", xlsx(changed)).status_code == 302
    assert copy(admin, "customers")[0][1]["phone"] == "010-1111-1111"
    assert copy(admin, "products") == products
    shown = admin.client.get(admin.url(URL)).context["sections"]
    assert {s.header.tab: s.moved for s in shown} == {"거래처": False, "주문": False, "품목": True}
    assert "머리 줄이 바뀜" in admin.client.get(admin.url(URL)).content.decode()


def test_file_never_overwrites_a_helper_copy() -> None:
    admin = filed(OFFICE_BOOK, OFFICE_MAP)
    helper = {"name": "도우미 볼펜", "unit": "EA"}
    with with_tenant(admin.tenant):
        snapshots.receive("products", "d", [{"row": 2, "id": "2001", "values": helper}])

    send(admin, "장부.xlsx", xlsx(OFFICE_BOOK))
    assert source(admin, "products") == "helper"
    assert copy(admin, "products") == [("2001", helper)]
    assert source(admin, "customers") == "file"
    # 다시 확인해도 도우미 탭은 저장한 파일에서 만들지 않는다
    assert confirm(admin, OFFICE_MAP).status_code == 302
    assert copy(admin, "products") == [("2001", helper)]
    with with_tenant(admin.tenant):
        assert mapping.confirmed_fields("products") is not None


def _paste(who: Seat, line: str, at: timedelta) -> Message:
    with use_clock(FixedClock(T0 + at)):
        assert who.client.post(who.url(), {"text": DAY + line}).status_code == 303
    with with_tenant(who.tenant):
        found = Message.objects.order_by("-paste__pasted_at", "-position").first()
    assert found is not None
    return found


def test_order_rows_without_id_count_for_duplicates_but_are_not_linked() -> None:
    # 해석기가 품목을 「다른 이름」으로 찾으므로 그 열이 있는 예에서 코드 열만 뺀다.
    kind, _, columns = FARM_MAP["주문"]
    admin = filed(FARM_BOOK, FARM_MAP | {"주문": (kind, "", columns)})
    with with_tenant(admin.tenant):
        assert services.ledger_rows() == []
        [row] = services.draft_ledger()
        assert (row.anon, row.customer_code, row.code) == (True, "C1", "F03")

    order = _paste(admin, "[박말순] [오전 9:00] 고토 4포", timedelta())
    page = admin.client.get(admin.url(f"?m={order.id}")).content.decode()
    assert "장부에 같은 주문" in page

    change = _paste(admin, "[박말순] [오전 9:05] 고토 8포로 변경해주세요", timedelta(minutes=5))
    with with_tenant(admin.tenant):
        draft = services.current_draft(change)
        assert (draft.kind, draft.links, draft.link_note) == ("change", [], LINK_MANUAL)
    assert LINK_MANUAL in admin.client.get(admin.url(f"?m={change.id}")).content.decode()


def test_copies_stay_inside_the_tenant() -> None:
    admin = filed(OFFICE_BOOK, OFFICE_MAP)
    other = seat("bravo", role="admin")
    for who in (other, admin):
        with with_tenant(who.tenant):
            count = 0 if who is other else 3
            assert Snapshot.objects.count() == count
            assert SheetBinding.objects.count() == count
    assert_isolated(other, ["customers/", URL], ["문구점", "data-origin"])
    send(other, "장부.xlsx", xlsx(FARM_BOOK))
    confirm(other, FARM_MAP)
    assert copy(admin, "customers") == [("1001", {"name": "문구점", "contact": "김"})]
    assert [key for key, _ in copy(other, "customers")] == ["C1"]


def test_upload_and_confirm_say_how_many_rows_went_in_and_why_others_did_not() -> None:
    customers = [
        ["거래처코드", "상호", "전화번호"],
        ["C1", "박말순", ""],
        ["", "코드없는집", ""],
        ["C2", "겹친집", ""],
        ["C2", "또겹친집", ""],
        ["C3", "이순자", ""],
    ]
    book = FARM_BOOK | {"거래처": customers}
    admin = seat("alpha", role="admin")
    assert send(admin, "장부.xlsx", xlsx(book)).status_code == 302
    admin.client.get(admin.url(URL))  # 올림 알림을 비운다
    said = (
        "거래처 2곳 들어옴 · 3줄 빠짐(코드 없음 1, 코드 겹침 2) · 품목 1개 들어옴 · 주문 1줄 들어옴"
    )
    assert confirm(admin, FARM_MAP).status_code == 302
    assert f"판 1 확인됨 · {said}" in admin.client.get(admin.url(URL)).content.decode()
    # 확인한 맞춤이 있는 채로 다시 올려도 같은 결과를 알린다
    assert send(admin, "장부.xlsx", xlsx(book)).status_code == 302
    assert said in admin.client.get(admin.url(URL)).content.decode()

    who = admin.user.email.split("@")[0]
    for path in ("customers/", URL, "prices/"):
        page = admin.client.get(admin.url(path)).content.decode()
        assert f"<span data-origin>파일 · {who} · " in page, path
        assert re.search(r"<span data-origin>[^\n]*?</span> · \d+줄</span>", page), path
