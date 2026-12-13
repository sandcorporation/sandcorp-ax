"""단어지도 화면: 보고 찾기, 고치기·지우기·전체로 올리기, 관리자만, 테넌트 격리."""

from __future__ import annotations

from datetime import date
from html import unescape
from typing import Any

import pytest
from sandcorp_kit.core.context import with_tenant

from accounts.models import Invite
from accounts.testing import Seat, assert_closed, assert_isolated, seat
from intake.models import Message, Paste
from orders import reference
from orders.models import OrderLine, Word
from orders.wordmap import Checked, Line, find, learn

DATA: dict[str, Any] = {
    "customers": [{"code": "C1", "name": "한들농원"}, {"code": "C2", "name": "새벽상회"}],
    "products": [
        {"code": "W1", "name": "흰 비닐", "unit": "롤", "aliases": ["하얀거"]},
        {"code": "F1", "name": "석회고토", "unit": "포"},
    ],
}


@pytest.fixture
def who(db: None) -> Seat:
    who = seat("alpha")
    with with_tenant(who.tenant):
        reference.replace(DATA)
        learn(
            Checked(
                "C1",
                "한들네",
                lines=(
                    Line(said="두꺼운거", code="F1", unit_said="봉", qty_said=2, unit="포", qty=1),
                ),
            )
        )
    return who


def _page(who: Seat, query: str = "") -> str:
    response = who.client.get(who.url("words/") + query)
    assert response.status_code == 200
    return unescape(response.content.decode())


def _word(who: Seat, word: str, **filters: Any) -> Word:
    with with_tenant(who.tenant):
        return Word.objects.get(word=word, deleted=False, **filters)


def _post(who: Seat, action: str, word_id: str, **data: str) -> Any:
    return who.client.post(who.url("words/"), {"action": action, "id": word_id, **data})


def _listed(who: Seat, q: str) -> set[str]:
    response = who.client.get(who.url("words/"), {"q": q})
    return {r.word for r in response.context["rows"]}


def test_each_word_shows_kind_code_layer_source_and_can_be_searched(who: Seat) -> None:
    body = _page(who)
    for text in ("두꺼운거", "거래처", "품목", "단위", "한들농원", "전체", "단가표", "직원"):
        assert text in body
    assert ">0.5</span> 포" in body and "석회고토" in body
    assert _listed(who, "두꺼운") == {"두꺼운거"}
    assert _listed(who, "흰비닐") == {"하얀거"}  # 품목 이름
    assert _listed(who, "한들") == {"두꺼운거", "봉", "한들네"}  # 거래처 이름
    assert _listed(who, "w1") == {"하얀거"}  # 코드
    assert "찾는 말이 없습니다" in _page(who, "?q=없는말")


def test_removed_word_asks_again_and_keeps_confirmed_orders(who: Seat) -> None:
    row = _word(who, "하얀거")
    with with_tenant(who.tenant):
        paste = Paste.objects.create(text="하얀거 3롤")
        message = Message.objects.create(paste=paste, position=0, text=paste.text)
        OrderLine.objects.create(
            ref="r1", message=message, received_on=date(2026, 12, 1), source="카톡",
            customer_code="C2", customer_name="새벽상회", item_raw="하얀거", code="W1",
            qty=3, unit="롤",
        )  # fmt: skip
        assert [h.code for h in find("하얀거", "C2").common] == ["W1"]
    assert "되돌릴 수 없습니다" in _page(who, f"?act=delete&w={row.pk}")
    assert _post(who, "delete", row.pk).status_code == 303
    with with_tenant(who.tenant):
        got = find("하얀거", "C2")
        assert not got.common and not got.own
        reference.replace_part("products", DATA["products"])  # 다시 올려도 되살지 않는다
        assert not find("하얀거").common
    assert _post(who, "delete", row.pk).status_code == 404
    assert "하얀거" not in _listed(who, "")
    with with_tenant(who.tenant):
        assert list(OrderLine.objects.values_list("code", "item_raw")) == [("W1", "하얀거")]


def test_promoted_word_fills_other_customers(who: Seat) -> None:
    item, unit = _word(who, "두꺼운거"), _word(who, "봉")
    with with_tenant(who.tenant):
        assert not find("두꺼운거", "C2").common
    for row in (item, unit):
        assert _post(who, "promote", row.pk).status_code == 303
    with with_tenant(who.tenant):
        assert [(h.code, h.source) for h in find("두꺼운거", "C2").common] == [("F1", "staff")]
        assert [h.ratio for h in find("봉", "C2", kind="unit", item="F1").common] == [0.5]
        assert [h.code for h in find("두꺼운거", "C1").own] == ["F1"]
    # 거래처를 부르는 말은 층이 없어 올릴 것이 없다
    assert _post(who, "promote", _word(who, "한들네").pk).status_code == 404


def test_edit_replaces_the_row_and_rejects_bad_values(who: Seat) -> None:
    row = _word(who, "하얀거")
    bad = _post(who, "edit", row.pk, word="하얀거", code="X9")
    assert bad.status_code == 400 and "기준 자료에 없는 코드" in bad.content.decode()
    assert _post(who, "edit", row.pk, word=" ", code="W1").status_code == 400
    assert _post(who, "edit", row.pk, word="하얀거", code="W1").status_code == 303  # 그대로
    assert _word(who, "하얀거").source == "sheet"
    assert _post(who, "edit", row.pk, word="하얀 비닐거", code="F1").status_code == 303
    with with_tenant(who.tenant):
        assert not find("하얀거").common
        assert [(h.code, h.source) for h in find("하얀비닐거").common] == [("F1", "staff")]
        reference.replace_part("products", DATA["products"])
        assert not find("하얀거").common
    unit = _word(who, "봉")
    assert _post(who, "edit", unit.pk, word="봉", ratio="0").status_code == 400
    assert _post(who, "edit", unit.pk, word="봉", ratio="2").status_code == 303
    assert _word(who, "봉").ratio == 2


def test_only_the_admin_opens_it(who: Seat) -> None:
    staff = seat("alpha", role=Invite.Role.STAFF)
    row = _word(who, "하얀거")
    assert staff.client.get(staff.url("words/")).status_code == 403
    assert _post(staff, "delete", row.pk).status_code == 403
    assert "단어지도" not in staff.client.get(staff.url("customers/")).content.decode()
    assert "단어지도" in who.client.get(who.url("customers/")).content.decode()
    other = seat("beta")
    assert_closed(other, who, ["words/"])
    assert_isolated(other, ["words/", "words/?q=한들"], ["두꺼운거", "한들농원"])
    assert _post(other, "delete", row.pk).status_code == 404
