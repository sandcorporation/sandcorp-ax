"""거래처 추가 칸과 역할(동명 구분·넘길 담당자) — 해석기 시험(DB 없이, 명세 #239 5절)."""

from __future__ import annotations

from datetime import date
from typing import Any

import pytest

from orders import ai, judge, parser
from orders.templatetags.orders_tags import customer_line, twin_value

ROLES = {"twin": "마을", "owner": "담당영업"}
TWIN_WARN = "후보끼리 마을이 같음 — 전화번호로 구분"
PHONE_WARN = "후보끼리 전화번호가 같음 — 거래처 중복 등록 의심"


def _customer(code: str, phone: str, **extra: str) -> dict[str, Any]:
    return {"code": code, "name": "김철수", "phone": phone, "extra": extra}


def _ref(*customers: dict[str, Any], roles: dict[str, str] | None = None) -> parser.Reference:
    return parser.reference_from_dict({"customers": list(customers), "roles": roles or {}})


def _two(first: str, second: str, roles: dict[str, str] | None = ROLES) -> parser.Reference:
    return _ref(
        _customer("C1", "010-0000-0001", 마을=first, 담당영업="성영업"),
        _customer("C2", "010-0000-0002", 마을=second),
        roles=roles,
    )


# ── 동명 안내·경고 ───────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("roles", "how"), [(ROLES, "마을·전화로 고르세요"), (None, "전화로 고르세요")]
)
def test_same_name_guide_names_the_twin_column(roles: dict[str, str] | None, how: str) -> None:
    pick = parser.resolve_customer(_two("윗마을", "아랫마을", roles), "김철수")
    assert pick.reason == f"「김철수」 동명 2곳 — {how}"
    assert pick.warn == ""


@pytest.mark.parametrize(
    ("first", "second", "roles", "warn"),
    [
        ("윗마을", "윗마을", ROLES, TWIN_WARN),
        ("윗마을", "윗마을", None, ""),
        ("", "", ROLES, ""),  # 빈 값은 같음으로 세지 않는다
        ("윗마을", "", ROLES, ""),
    ],
)
def test_same_twin_value_warns(
    first: str, second: str, roles: dict[str, str] | None, warn: str
) -> None:
    assert parser.resolve_customer(_two(first, second, roles), "김철수").warn == warn


@pytest.mark.parametrize("roles", [ROLES, None])
def test_same_phone_warns_first(roles: dict[str, str] | None) -> None:
    ref = _ref(
        _customer("C1", "010-0000-0001", 마을="윗마을"),
        _customer("C2", "010-0000-0001", 마을="윗마을"),
        roles=roles,
    )
    assert parser.resolve_customer(ref, "김철수").warn == PHONE_WARN


def test_no_extra_columns_tell_apart_by_phone_only() -> None:
    ref = _ref(_customer("C1", "010-0000-0001"), _customer("C2", "010-0000-0002"), roles=ROLES)
    pick = parser.resolve_customer(ref, "김철수")
    assert (pick.reason, pick.warn) == ("「김철수」 동명 2곳 — 마을·전화로 고르세요", "")
    assert parser.customer_label(ref, ref.customer("C1")) == "김철수 · 010-0000-0001"


# ── 표시 줄·넘길 일 ──────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("value", "roles", "label"),
    [
        ("윗마을", ROLES, "김철수 · 윗마을 · 010-0000-0001"),
        ("", ROLES, "김철수 · 010-0000-0001"),
        ("윗마을", None, "김철수 · 010-0000-0001"),
    ],
)
def test_customer_label(value: str, roles: dict[str, str] | None, label: str) -> None:
    ref = _two(value, "아랫마을", roles)
    found = ref.customer("C1")
    assert found is not None
    assert parser.customer_label(ref, found) == label
    assert customer_line(found, ref) == label


def _one(owner: str, roles: dict[str, str] | None) -> parser.Reference:
    return _ref(_customer("C1", "010-0000-0001", 마을="윗마을", 담당영업=owner), roles=roles)


def _price_question(ref: parser.Reference) -> parser.Draft:
    draft = parser.parse(ref, "단가 알려주세요", sender="김철수", at="2026-04-14 09:00")
    assert (draft.kind, draft.customer.code) == ("other", "C1")
    return draft


@pytest.mark.parametrize(
    ("owner", "roles", "to"),
    [
        ("성영업", ROLES, "담당영업(성영업)"),
        ("", ROLES, "담당영업"),  # 그 거래처 값이 비었다
        ("성영업", None, "담당영업"),
    ],
)
def test_price_question_goes_to_the_owner(
    owner: str, roles: dict[str, str] | None, to: str
) -> None:
    assert [h.to for h in _price_question(_one(owner, roles)).handoffs] == [to]


@pytest.mark.parametrize(
    ("roles", "who"),
    [
        (ROLES, "김철수 · 윗마을 · 010-0000-0001"),
        (None, "김철수 · 010-0000-0001"),
    ],
)
def test_confirmed_handoff_carries_the_label(roles: dict[str, str] | None, who: str) -> None:
    ref = _one("성영업", roles)
    done = parser.confirm(ref, _price_question(ref), parser.State())
    assert [h.customer for h in done.state.handoffs] == [who]


# ── 같음 후보·배차표·AI 후보 ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize(("roles", "shown"), [(ROLES, "윗마을"), (None, "")])
def test_same_candidates_keep_no_twin_value(roles: dict[str, str] | None, shown: str) -> None:
    """저장하는 후보에는 코드·이름·근거만, 동명 구분 값은 그릴 때 찾는다."""
    ref = _two("윗마을", "아랫마을", roles)
    party = judge.Party("김철수", "010-0000-0001")
    (found,) = judge.judge(ref, party, today=date(2026, 4, 14)).candidates
    assert sorted(found) == ["code", "name", "reasons"]
    assert twin_value(ref, found["code"]) == shown
    assert twin_value(ref, "없는코드") == ""


@pytest.mark.parametrize(
    ("code", "roles", "twin"),
    [("C1", ROLES, "윗마을"), ("C2", ROLES, ""), ("C1", None, ""), ("C9", ROLES, "")],
)
def test_dispatch_row_twin(code: str, roles: dict[str, str] | None, twin: str) -> None:
    ref = _two("윗마을", "", roles)
    row = parser.Row(id="S1", received_at="2026-04-14", customer_code=code, delivery_date="d")
    (line,) = parser.dispatch_rows(ref, [row], "d")
    assert (line["twin"], line["duplicated"]) == (twin, False)


@pytest.mark.parametrize(("roles", "found"), [(ROLES, ["C2"]), (None, [])])
def test_ai_shortlist_scores_the_twin_value(roles: dict[str, str] | None, found: list[str]) -> None:
    ref = _two("윗마을", "솔내읍", roles)
    draft = parser.parse(ref, "솔내읍", sender="", at="2026-04-14 09:00")
    assert ai.shortlist(ref, draft, ["customer"]).customers == found


# ── 기준 자료 JSON ───────────────────────────────────────────────────────────────────────


def test_roles_and_extra_are_read_from_json() -> None:
    ref = _ref(
        {"code": "C1", "name": "가", "address": "솔길 1", "extra": {"마을": "윗마을", "빈칸": ""}},
        roles=ROLES,
    )
    assert (ref.twin_key, ref.owner_key) == ("마을", "담당영업")
    found = ref.customer("C1")
    assert found is not None
    assert (found.extra, found.address) == ((("마을", "윗마을"),), "솔길 1")
    assert (ref.twin(found), ref.owner(found)) == ("윗마을", "")


def test_without_roles_both_keys_are_empty() -> None:
    ref = parser.reference_from_dict({"customers": [{"code": "C1", "name": "가"}]})
    assert (ref.twin_key, ref.owner_key) == ("", "")
    assert ref.customers[0].extra == ()


def test_copy_columns_and_old_keys_become_extra() -> None:
    """사본 줄의 `extra:<이름>` 키와 옛 키 `kind`·`village`·`sales`."""
    ref = _ref(
        {"code": "C1", "name": "가", "extra:구역": "3"},
        {"code": "C2", "name": "나", "kind": "농가", "village": "솔내읍", "sales": "배성호"},
        {"code": "C3", "name": "다", "village": ""},
    )
    assert [c.extra for c in ref.customers] == [
        (("구역", "3"),),
        (("구분", "농가"), ("마을", "솔내읍"), ("담당영업", "배성호")),
        (),
    ]
