"""뒤 판이 저장한 초안(모르는 칸)도 열린다 — 배포를 되돌릴 수 있다(#425)."""

from dataclasses import replace
from typing import Any

import pytest
from sandcorp_kit.core.context import with_tenant

from accounts.testing import Seat
from intake.models import Message
from orders import draft as drafting
from orders.tests.test_customers import _confirm, _fresh, _page, _step
from orders.tests.test_ledger_writes import NEW_ROW, _drafted, _report
from slack.tests.test_cards import _fake, _paste, _posted, _work, a  # noqa: F401  (fixture)

pytestmark = pytest.mark.usefixtures("recorded_drafts")

ASK: dict[str, Any] = {
    "kind": "date",
    "words": ["내일", "모레"],
    "options": ["2026-04-15", "2026-04-16"],
}


def _later(draft: dict[str, Any]) -> dict[str, Any]:
    """저장된 초안의 뿌리와 안쪽 자리마다 모르는 칸을 더하고, 물음 하나를 싣는다."""

    def more(d: dict[str, Any]) -> dict[str, Any]:
        return d | {"later": "뒤 판의 값"}

    out = more(draft) | {"asks": [more(ASK | {"answer": ""})], "customer": more(draft["customer"])}
    for key in ("lines", "past_orders", "links", "handoffs"):
        out[key] = [more(x) for x in draft[key]]
    out["consult"] = more(draft["consult"])
    out["unit_memory"] = {k: more(v) for k, v in draft["unit_memory"].items()}
    return out


def _spoil(who: Seat, *messages: Message) -> None:
    with with_tenant(who.tenant):
        for m in Message.objects.filter(pk__in=[m.pk for m in messages]):
            m.draft = _later(m.draft)
            m.save(update_fields=["draft"])


def test_unknown_fields_are_dropped_and_known_values_kept() -> None:
    draft = drafting.Draft(
        original="원문",
        text="상토 10포",
        sender="들녘농원",
        at="09:00",
        date="2026-04-14",
        kind="order",
        kind_reason="",
        customer=drafting.CustomerPick("C007", ["C007"], "전화"),
        lines=[drafting.Line(raw="상토 10포", code="P1", qty=10)],
        past_orders=[drafting.PastOrder("o1", "P1", 5, "포", "2026-04-01", "상토 5포")],
        links=[drafting.Link("o1", "상토 5포", "P1", "선우길")],
        consult=drafting.Consult(True, "상담"),
        handoffs=[drafting.Handoff("담당", "사유")],
        unit_memory={"P1": drafting.UnitMemo("포", 1)},
    )
    stored = drafting.draft_to_dict(draft)
    assert drafting.draft_from_dict(stored) == draft
    asked = replace(draft, asks=[drafting.Ask(**ASK, answer="")])
    assert drafting.draft_from_dict(_later(stored)) == asked


def test_list_case_and_write_state_screens_open(db: None, a: Seat) -> None:  # noqa: F811
    first, second = _drafted(a)  # 같은 새 손님의 주문 둘, 첫 건은 확인해 뒀다
    assert _step(a, first, "write", **NEW_ROW).status_code == 303
    _report(a, "failed", {"error": "저장 실패"})
    _spoil(a, first, second)

    assert a.client.get(a.url()).status_code == 200  # 확인할 건 목록
    assert "상토" in _page(a, second)  # 그 건 화면
    for path in (f"?m={second.pk}", f"?m={first.pk}", "writes/", "writes/customers/"):
        assert a.client.get(a.url(path), follow=True).status_code == 200, path


def test_confirmed_case_write_state_screen_opens(db: None, a: Seat) -> None:  # noqa: F811
    first, second = _drafted(a)
    assert _step(a, first, "write", **NEW_ROW).status_code == 303
    _report(a, "done")
    assert _confirm(a, _fresh(a, second)).status_code == 303
    _spoil(a, first, second)

    for path in ("", f"?m={second.pk}", "writes/", "writes/customers/"):
        assert a.client.get(a.url(path), follow=True).status_code == 200, path


def test_slack_card_is_drawn(db: None, a: Seat) -> None:  # noqa: F811
    messages = _paste(a)
    _spoil(a, *messages)

    _work()

    assert len(_posted()) == len(messages)
