"""거래처 목록·검색(명세 #239 2·3절): 검색 규칙, 전체 결과 수, 추가 칸 머리, 빈 상태, 권한."""

from __future__ import annotations

from datetime import UTC, datetime
from html import unescape
from typing import Any
from urllib.parse import urlencode

import pytest
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.perm.models import RoleAssignment

from accounts.models import Invite
from accounts.testing import Seat, assert_closed, assert_isolated, seat
from connector.models import ColumnMap, Snapshot
from orders import reference
from orders.models import Customer

READ_AT = datetime(2026, 4, 13, 23, 40, tzinfo=UTC)


def _customers(who: Seat, *rows: dict[str, Any]) -> None:
    with with_tenant(who.tenant):
        Customer.objects.bulk_create(Customer(tenant=who.tenant, **r) for r in rows)


def _page(who: Seat, **params: str) -> str:
    response = who.client.get(who.url("customers/") + (f"?{urlencode(params)}" if params else ""))
    assert response.status_code == 200
    return unescape(response.content.decode())


def _codes(who: Seat, query: str) -> list[str]:
    response = who.client.get(who.url("customers/"), {"q": query})
    return [c.code for c, _ in response.context["rows"]] if "rows" in response.context else []


def _head(who: Seat) -> list[str]:
    return list(who.client.get(who.url("customers/")).context["columns"])


@pytest.fixture
def who(db: None) -> Seat:
    return seat("alpha", role=Invite.Role.STAFF)


@pytest.mark.parametrize(
    ("query", "codes"),
    [
        ("김 철수", ["C0041"]),  # 이름: 빈칸 무시 부분
        ("농원", ["C0042"]),
        ("박 성호", ["C0042"]),  # 담당자: 빈칸 무시 부분
        ("c004", ["C0041", "C0042"]),  # 코드: 대소문자 무시 앞 일치
        ("0042", ["C0042"]),  # 코드 가운데는 아니고, 숫자 4자라 전화에 맞는다
        ("004", []),  # 코드 앞이 아니고 숫자 4자 미만
        ("010-1234", ["C0041"]),  # 전화: 숫자만 견준다
        ("234", []),  # 숫자 3자는 전화로 찾지 않는다
        ("윗마을", []),  # 추가 칸 값은 찾지 않는다
    ],
)
def test_search_rules(who: Seat, query: str, codes: list[str]) -> None:
    _customers(
        who,
        {"code": "C0041", "name": "김철수", "phone": "010-1234-5678", "extra": {"마을": "윗마을"}},
        {"code": "C0042", "name": "박 농원", "contact": "박성호", "phone": "041-900-4200"},
    )
    assert _codes(who, query) == codes


def test_count_is_the_whole_result_and_pages_hold_a_hundred(who: Seat) -> None:
    _customers(who, *({"code": f"C{n:04}", "name": f"농원{n}"} for n in range(1, 103)))
    _customers(who, {"code": "D0001", "name": "상회"})
    first = who.client.get(who.url("customers/"), {"q": "농원"})
    assert 'role="status" tabindex="-1" data-focus>102곳</p>' in first.content.decode()
    assert len(first.context["rows"]) == 100
    assert "?q=%EB%86%8D%EC%9B%90&amp;page=2" in first.content.decode()
    second = _page(who, q="농원", page="2")
    assert ">102곳</p>" in second
    assert "C0101" in second and "C0100" not in second and "다음 쪽" not in second
    assert ">103곳</p>" in _page(who)


def test_no_result_offers_to_clear_the_query(who: Seat) -> None:
    _customers(who, {"code": "C001", "name": "김철수"})
    body = _page(who, q="최영감")
    assert ">0곳</p>" in body
    assert "「최영감」에 맞는 거래처가 없습니다" in body
    assert 'href="?cleared=1">검색어 지우기</a>' in body and "<table" not in body
    assert 'placeholder="이름 · 코드 · 전화 · 담당자" data-focus>' in _page(who, cleared="1")


def test_row_links_to_the_detail_address_and_nothing_writes(who: Seat) -> None:
    _customers(who, {"code": "C/1", "name": "김철수"})
    body = _page(who)
    assert f'href="{who.url("customers/C/1/")}">김철수</a>' in body
    assert "<caption>거래처</caption>" in body
    assert 'method="post"' not in body.split("<main", 1)[1]  # 틀의 로그아웃 폼은 본문 밖이다


@pytest.mark.parametrize(
    ("role", "linked"), [(Invite.Role.OWNER, True), (Invite.Role.STAFF, False)]
)
def test_empty_copy(db: None, role: str, linked: bool) -> None:
    who = seat("alpha", role=role)
    body = _page(who)
    assert "거래처 사본이 없습니다" in body and 'type="search"' not in body
    assert (f'href="{who.url("settings/ledger-map/")}">장부 칸 맞추기</a></p>' in body) is linked


def test_read_time_shows_only_with_a_customer_snapshot(who: Seat) -> None:
    with with_tenant(who.tenant):
        reference.replace({"customers": [{"code": "C001", "name": "김철수", "phone": ""}]})
        Snapshot.objects.create(sheet="orders", read_at=READ_AT, digest="x")
    body = _page(who)
    assert "김철수" in body and "data-origin" not in body
    with with_tenant(who.tenant):
        Snapshot.objects.create(sheet="customers", read_at=READ_AT, digest="x")
    assert '사본 <span data-origin>도우미 · <span class="ax-mono">4/14 08:40</span>' in _page(who)


def test_columns_without_a_mapping_come_from_the_copy_in_code_order(who: Seat) -> None:
    _customers(
        who,
        {"code": "C002", "name": "둘", "extra": {"바": "6", "마": "5", "라": "4", "가": "x"}},
        {"code": "C001", "name": "하나", "extra": {"다": "3", "가": "1"}},
        {"code": "C003", "name": "셋", "extra": {"사": "7"}},
    )
    assert _head(who) == ["가", "다", "라", "마", "바"]
    assert 'data-label="가"><span class="ax-cards-value">1</span>' in _page(who)


def test_columns_with_a_mapping_follow_the_ledger_columns(who: Seat) -> None:
    _customers(who, {"code": "C001", "name": "하나", "extra": {"옛칸": "남은 값"}})
    columns = [("AA", "extra:일곱"), ("B", "name"), ("C", "extra:셋"), ("D", "extra:넷")]
    columns += [("E", "extra:다섯"), ("F", "extra:여섯"), ("Z", "extra:끝")]
    with with_tenant(who.tenant):
        for column, field in columns:
            ColumnMap.objects.create(
                kind="customers", column=column, model_field=field,
                source=ColumnMap.Source.ADMIN, confirmed_at=READ_AT,
            )  # fmt: skip
        ColumnMap.objects.create(
            kind="customers", column="A", model_field="extra:제안", source=ColumnMap.Source.AI
        )
    assert _head(who) == ["셋", "넷", "다섯", "여섯", "끝"]


def test_mapping_without_extra_columns_shows_the_fixed_four(who: Seat) -> None:
    _customers(who, {"code": "C001", "name": "하나", "extra": {"옛칸": "남은 값"}})
    with with_tenant(who.tenant):
        ColumnMap.objects.create(
            kind="customers", column="B", model_field="name",
            source=ColumnMap.Source.ADMIN, confirmed_at=READ_AT,
        )  # fmt: skip
    assert _head(who) == []


def test_nav_has_the_list_in_the_order_flow(who: Seat) -> None:
    body = _page(who)
    assert f'href="{who.url("customers/")}" title="거래처" aria-current="page"' in body


def test_without_the_scope_it_is_forbidden(who: Seat) -> None:
    with with_tenant(who.tenant):
        RoleAssignment.objects.filter(membership__user=who.user).delete()
    for path in ("customers/", "customers/C001/"):
        response = who.client.get(who.url(path), HTTP_ACCEPT="text/html")
        assert response.status_code == 403
        assert ">권한이 없습니다</h1>" in response.content.decode()


def test_other_tenant_sees_nothing(two_tenants: tuple[Seat, Seat]) -> None:
    alpha, bravo = two_tenants
    _customers(alpha, {"code": "C001", "name": "알파만의거래처", "extra": {"알파칸": "값"}})
    _customers(bravo, {"code": "C001", "name": "브라보거래처"})
    assert_isolated(bravo, ["customers/"], ["알파만의거래처", "알파칸"])
    assert_closed(bravo, alpha, ["customers/"])
