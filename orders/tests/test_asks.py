"""줄에 담지 못해 사람이 골라야 하는 것(`Ask`)이 초안의 저장·열기·확인 길을 지난다.

물음을 만드는 해석은 아직 없어 초안에 물음을 직접 넣어 본다."""

from __future__ import annotations

import json
from typing import Any

import pytest
from django.http import QueryDict
from sandcorp_kit.core.context import with_tenant

from accounts.testing import Seat
from intake import confirming, flows
from intake.models import Message
from orders import flow, services
from orders import parser as P
from orders.models import OrderLine
from orders.tests.test_customers import HEAD, _card, _confirm, _fresh, _load, _page, _paste
from orders.tests.test_parser_quantity import PRICE_LISTS

pytestmark = pytest.mark.usefixtures("old_drafts")

REF = P.reference_from_dict({"products": PRICE_LISTS["agri"], "customers": []})
ASK = {"kind": "places", "words": ["2층", "3층"], "options": ["each", "total"], "answer": ""}


def _draft(text: str = "상토 10포") -> P.Draft:
    return P.parse(REF, text, today="2026-04-14")


def _asking(**changes: str) -> P.Draft:
    draft = _draft()
    draft.asks = [P.Ask("places", ["2층", "3층"], ["each", "total"], **changes)]
    return draft


def _stored(draft: P.Draft) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(json.dumps(P.draft_to_dict(draft)))
    return data


def test_saved_draft_opens_with_its_asks_and_answer() -> None:
    draft = _asking(answer="each")
    assert P.draft_from_dict(_stored(draft)).asks == draft.asks


def test_draft_from_before_asks_opens_without_them() -> None:
    old = _stored(_draft())
    del old["asks"]
    assert P.draft_from_dict(old).asks is None


def test_draft_saved_by_a_later_version_opens() -> None:
    data = _stored(_asking())
    data["later"] = 1
    for part in (data["customer"], data["lines"][0], data["consult"], data["asks"][0]):
        part["later"] = 1
    assert P.draft_from_dict(data).asks == _asking().asks


def test_unanswered_ask_blocks_and_answer_opens_it() -> None:
    asked = [m for m in P.validate(REF, _asking()) if m["field"].startswith("ask.")]
    assert asked == [{"field": "ask.places", "msg": "수량(2층·3층 곳마다인지)"}]
    answered = P.validate(REF, _asking(answer="total"))
    assert not [m for m in answered if m["field"].startswith("ask.")]


def test_date_ask_is_answered_by_the_delivery_date() -> None:
    draft = _draft()
    draft.asks = [P.Ask("date", ["내일", "모레"], ["2026-04-15", "2026-04-16"])]
    draft.delivery_date = ""
    assert {"field": "ask.date", "msg": "배송일(내일·모레)"} in P.validate(REF, draft)
    draft.delivery_date = "2026-04-16"
    assert not [m for m in P.validate(REF, draft) if m["field"] == "ask.date"]


def test_answer_counts_as_a_change_only_when_there_is_an_ask() -> None:
    orders = flow.OrderFlow()
    plain, blank, picked = (_stored(d) for d in (_draft(), _asking(), _asking(answer="each")))
    before = {k: v for k, v in plain.items() if k != "asks"}
    assert orders.versioned(plain) == orders.versioned(before)
    assert orders.versioned(blank) != orders.versioned(picked)


def test_choosing_another_customer_keeps_the_answer() -> None:
    draft = P.set_customer(REF, _asking(answer="each"), "C001", [])
    assert draft.asks == _asking(answer="each").asks


def test_turning_other_into_order_reads_the_asks() -> None:
    draft = _draft("안녕하세요")
    assert (draft.kind, draft.asks) == ("other", None)
    assert P.set_kind(REF, draft, "order", []).asks == []


def test_form_carries_the_answers() -> None:
    assert flow.edits(QueryDict("kind=order&ask-places=each")).answers == {"places": "each"}


KNOWN = HEAD + "[박말순] [오전 9:00] "


def _ask_in(who: Seat, m: Message) -> None:
    with with_tenant(who.tenant):
        m.draft["asks"] = [ASK]
        m.save(update_fields=["draft"])


def test_ask_blocks_web_and_slack_until_answered(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    _load(a)
    (m,) = _paste(a, KNOWN + "상토 10포")
    _ask_in(a, m)
    blocked = _confirm(a, m)
    assert blocked.status_code == 400
    assert "수량(2층·3층 곳마다인지)" in blocked.content.decode()
    with with_tenant(a.tenant):
        assert confirming.confirm_draft(m.pk, a.user, via="slack") == 1

    # 답을 고르고 줄을 더해도(답 칸 없는 폼 포함) 답은 남는다
    form = _card(a, _fresh(a, m)) | {"ask-places": "each", "action": "add_line"}
    assert a.client.post(a.url(f"m/{m.pk}/"), form).status_code == 303
    assert _fresh(a, m).draft["asks"][0]["answer"] == "each"
    form = _card(a, _fresh(a, m)) | {"drop-1": "1", "action": "add_line"}
    assert a.client.post(a.url(f"m/{m.pk}/"), form).status_code == 303
    with with_tenant(a.tenant):
        fresh = Message.objects.get(pk=m.pk)
        assert flows.of(fresh).confirm_form(fresh)["ask-places"] == "each"
        assert not [x for x in flows.of(fresh).missing(fresh) if x["field"].startswith("ask.")]


def test_old_order_draft_gets_its_asks_when_opened(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    _load(a)
    (m,) = _paste(a, KNOWN + "상토 10포")
    with with_tenant(a.tenant):
        del m.draft["asks"]
        lines = m.draft["lines"]
        draft = services.current_draft(m)
    assert draft.asks == []
    assert [line.raw for line in draft.lines] == [x["raw"] for x in lines]


def test_blocked_text_shows_the_unknown_item_and_confirms_after_a_pick(
    two_tenants: tuple[Seat, Seat],
) -> None:
    a, _ = two_tenants
    _load(a)
    text = "상토 10포 호미 3자루"
    (m,) = _paste(a, KNOWN + text)
    assert "호미 · 단가표에 없음" in _page(a, m)
    blocked = a.client.post(a.url(f"m/{m.pk}/"), _card(a, m) | {"action": "confirm"})
    assert blocked.status_code == 400 and "빈 칸: 2줄 품목" in blocked.content.decode()
    form = _card(a, _fresh(a, m)) | {"code-1": "M04", "unit-1": "묶음", "action": "confirm"}
    assert a.client.post(a.url(f"m/{m.pk}/"), form).status_code == 303
    with with_tenant(a.tenant):
        saved = list(OrderLine.objects.filter(message=m).order_by("ref"))
    assert [(x.code, int(x.qty), x.item_raw) for x in saved] == [
        ("M05", 10, text),
        ("M04", 3, text),
    ]
