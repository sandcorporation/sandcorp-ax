"""거래처 상세와 카드·넘길 일의 거래처 링크(명세 #239 2·3절)."""

from __future__ import annotations

import re
from datetime import UTC, date, datetime
from html import unescape

import pytest
from sandcorp_kit.core.context import with_tenant

from accounts.testing import Seat, assert_closed
from connector.models import ColumnMap, Snapshot
from intake import shell
from intake.models import Handoff, Message
from orders.models import Customer, OrderLine
from orders.tests.test_customer_code import _hold, _order
from orders.tests.test_customers import _load, _page, _paste

pytestmark = pytest.mark.usefixtures("recorded_drafts")

AT = datetime(2026, 4, 14, 0, 0, tzinfo=UTC)


def _held(who: Seat, sender: str = "선우길") -> Message:
    """거래처 C007 의 건 하나를 보류해 넘길 일까지 만든다."""
    _load(who)
    (m,) = _paste(who, _order(sender, "계산서 좀 보내줘요"))
    _hold(who, m)
    return m


def _detail(who: Seat, code: str) -> str:
    response = who.client.get(who.url(f"customers/{code}/"))
    assert response.status_code == 200
    return unescape(response.content.decode())


def _headings(body: str) -> list[str]:
    return re.findall(r'<h2 id="c-[^"]*" class="sc-panel-title">([^<]*)</h2>', body)


def _line(
    who: Seat, m: Message, ref: str, day: int, item: str, code: str = "C007", product: str = "P1"
) -> None:
    with with_tenant(who.tenant):
        OrderLine.objects.create(
            ref=ref, message=m, received_on=date(2026, 4, day), source="카톡",
            customer_code=code, customer_name="선우길", item_raw=item, code=product,
            qty=3, unit="포", delivery_on=date(2026, 4, 20),
        )  # fmt: skip


def test_detail_shows_fields_orders_cases_and_handoffs(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    m = _held(a)
    _line(a, m, "r1", 10, "먼저 받은 상토")
    _line(a, m, "r2", 12, "나중에 받은 상토")
    _line(a, m, "r3", 13, "남의 주문", code="C001")
    with with_tenant(a.tenant):
        Customer.objects.filter(code="C007").update(
            address="윗길 1", extra={"마을": "윗마을", "비고": "창고 뒤"}
        )
        ColumnMap.objects.create(
            kind="customers", column="E", model_field="extra:마을", role=ColumnMap.Role.TWIN,
            source=ColumnMap.Source.ADMIN, confirmed_at=AT,
        )  # fmt: skip
        ColumnMap.objects.create(
            kind="customers", column="F", model_field="extra:비고",
            source=ColumnMap.Source.ADMIN, confirmed_at=AT,
        )  # fmt: skip
        handoff = Handoff.objects.get(message=m)
    body = _detail(a, "C007")

    assert '>선우길 <span class="ax-mono">C007</span></h1>' in body
    crumbs = body.split('<ol class="sc-topbar-crumbs">')[1].split("</ol>")[0]
    assert f'<a href="{a.url("customers/")}">거래처</a>' in crumbs
    assert '<span aria-current="page">선우길 C007</span>' in crumbs
    assert _headings(body) == ["칸", "최근 주문", "최근 건", "넘길 일"]
    assert "<dt>주소</dt><dd>윗길 1</dd>" in body
    assert '<dt>마을</dt><dd>윗마을 <span class="sc-badge sc-badge--info">동명 구분</span>' in body
    assert "<dt>비고</dt><dd>창고 뒤</dd>" in body
    assert re.findall(r'<th scope="col">([^<]*)</th>', body) == [
        "받은 날", "수량", "품목", "배송일", "회차",
    ]  # fmt: skip
    assert body.index("나중에 받은 상토") < body.index("먼저 받은 상토")
    assert "남의 주문" not in body and ">3포</td>" in body and ">4/20</td>" in body
    assert f'href="{a.url("w/orders/")}?m={m.pk}&from=list"' in body
    assert ">보류</span>" in body
    assert f'href="{a.url("handoffs/")}?h={handoff.pk}#h-{handoff.pk}"' in body
    assert ">안 넘김</span>" in body
    assert 'method="post"' not in body.split("<main", 1)[1]  # 틀의 로그아웃 폼은 본문 밖이다


def test_empty_subsections_say_so(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    _load(a)
    body = _detail(a, "C007")
    for empty in ("주문이 없습니다", "건이 없습니다", "넘길 일이 없습니다"):
        assert empty in body


def test_code_gone_from_the_copy_keeps_cases_and_handoffs(
    two_tenants: tuple[Seat, Seat],
) -> None:
    a, _ = two_tenants
    m = _held(a)
    with with_tenant(a.tenant):
        Customer.objects.filter(code="C007").delete()
    body = _detail(a, "C007")
    assert '>사본에 없는 거래처 <span class="ax-mono">C007</span></h1>' in body
    assert _headings(body) == ["최근 건", "넘길 일"]
    assert m.pk in body
    assert a.client.get(a.url("customers/NOPE/")).status_code == 404
    assert a.client.get(a.url("customers/a%00b/")).status_code == 404


def test_other_tenant_code_shows_nothing_of_theirs(two_tenants: tuple[Seat, Seat]) -> None:
    alpha, bravo = two_tenants
    m = _held(alpha)
    assert bravo.client.get(bravo.url("customers/C007/")).status_code == 404
    with with_tenant(bravo.tenant):
        Customer.objects.create(code="C007", name="브라보거래처")
    body = _detail(bravo, "C007")
    assert "브라보거래처" in body and "선우길" not in body and m.pk not in body
    assert_closed(bravo, alpha, ["customers/C007/"])


def _link(who: Seat, code: str, name: str) -> str:
    return (
        f'<a class="ax-link" href="{who.url(f"customers/{code}/")}" '
        f'aria-label="{name} {code} 거래처 보기">{name} 거래처 보기</a>'
    )


def test_card_links_to_the_saved_customer_only(
    two_tenants: tuple[Seat, Seat], monkeypatch: pytest.MonkeyPatch
) -> None:
    a, _ = two_tenants
    _load(a)
    (known,) = _paste(a, _order("선우길", "계산서 좀 보내줘요"))
    unknown = _paste(a)[-1]  # 새 거래처 카드
    assert (known.customer_code, unknown.customer_code) == ("C007", "")
    assert _link(a, "C007", "선우길") in _page(a, known)
    assert "거래처 보기" not in _page(a, unknown)

    real = shell.can
    monkeypatch.setattr(
        shell, "can", lambda request, scope: scope != "intake.paste" and real(request, scope)
    )
    assert "거래처 보기" not in _page(a, known)


def test_handoff_rows_link_the_name_only_when_they_have_a_code(
    two_tenants: tuple[Seat, Seat],
) -> None:
    a, _ = two_tenants
    m = _held(a)
    with with_tenant(a.tenant):
        linked = Handoff.objects.get(message=m)
        Handoff.objects.filter(pk=linked.pk).update(customer="선우길 · 윗마을 · 010-1")
        plain = Handoff.objects.create(
            message=m, to="경리", customer="들녘농원 · 010-2", text="글", reason="까닭"
        )
    body = a.client.get(a.url("handoffs/")).content.decode()
    assert f'<li id="h-{linked.pk}" tabindex="-1">' in body
    assert f'<li id="h-{plain.pk}" tabindex="-1">' in body
    assert _link(a, "C007", "선우길").replace(">선우길 거래처 보기<", ">선우길<") in body
    assert "</a> · 윗마을 · 010-1 · " in body
    assert '<div class="sc-list-title">들녘농원 · 010-2 · ' in body


def test_detail_names_empty_cells_the_item_and_the_copy_read_time(
    two_tenants: tuple[Seat, Seat],
) -> None:
    a, _ = two_tenants
    m = _held(a)
    _line(a, m, "r1", 10, "복합비료 3포 부탁", product="F01")
    with with_tenant(a.tenant):
        Customer.objects.filter(code="C007").update(phone="", address="", extra={"마을": ""})
        ColumnMap.objects.create(
            kind="customers", column="E", model_field="extra:마을",
            source=ColumnMap.Source.ADMIN, confirmed_at=AT,
        )  # fmt: skip
        Snapshot.objects.create(sheet="customers", read_at=AT, digest="x")
    body = _detail(a, "C007")
    assert "<dt>전화</dt><dd>사본에 값 없음</dd>" in body
    assert "<dt>마을</dt><dd>사본에 값 없음</dd>" in body
    orders = body.split("최근 주문")[1].split("최근 건")[0]
    assert "들찬 복합비료 21-17-17 20kg" in orders and "부탁" not in orders
    assert '사본 <span data-origin>도우미 · <span class="ax-mono">' in body
