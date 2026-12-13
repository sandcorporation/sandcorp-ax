"""공용 확인 함수: 웹과 Slack 이 같은 확인(확인·엑셀 쓰기 일감·원장 줄·카드 갱신 자리)을 쓴다.

Slack 확인은 저장된 초안 그대로 확인한다. 빈 칸·애매 칸·AI 후보만 있는 칸이 있으면 확인하지 않고
그 칸 수를 돌려준다.
"""

import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from django.http import QueryDict
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant

from accounts.testing import Seat
from connector.models import Write
from connector.testing import job_of
from intake import confirming, flows
from intake.models import LedgerEntry, Message
from orders import reference
from orders.models import OrderLine

pytestmark = pytest.mark.usefixtures("recorded_drafts")

DATA = Path(__file__).parent / "data" / "reference.json"
T0 = datetime(2026, 4, 14, 0, 0, tzinfo=UTC)
BATCH = (
    "--------------- 2026년 4월 14일 화요일 ---------------\n"
    "[선우길] [오전 5:50] 상토 삼십포\n"
    "[반영순] [오전 7:02] 진딧물약 세병 오늘 꼭"
)


def _paste(seat: Seat, text: str) -> list[Message]:
    with with_tenant(seat.tenant):
        reference.replace(json.loads(DATA.read_text()))
    with use_clock(FixedClock(T0)):
        assert seat.client.post(seat.url(), {"text": text}).status_code == 303
    with with_tenant(seat.tenant):
        return list(Message.objects.order_by("paste__pasted_at", "position"))


def _web_form(m: Message) -> dict[str, Any]:
    d = m.draft
    data: dict[str, Any] = {
        "kind": d["kind"],
        "customer": d["customer"]["code"] or "",
        "lines": str(len(d["lines"])),
        "delivery_date": d["delivery_date"],
        "note": d["note"],
        "link": d["selected_links"],
    }
    for i, line in enumerate(d["lines"]):
        data[f"code-{i}"] = line["code"] or ""
        data[f"qty-{i}"] = "" if line["qty"] is None else str(line["qty"])
        data[f"unit-{i}"] = line["unit"] or ""
    data["draft-version"] = flows.version(m)
    return data


def _outcome(seat: Seat) -> tuple[list[tuple[str, dict[str, Any]]], list[list[dict[str, Any]]]]:
    """원장 줄(행동, 줄 id·via·sent 뺀 data)과 쓰기 일감의 칸(id·입력자 뺀) — 테넌트끼리 견준다."""
    with with_tenant(seat.tenant):
        ledger = []
        for e in LedgerEntry.objects.order_by("at", "pk"):
            data = {k: v for k, v in e.data.items() if k not in ("via", "sent", "added", "writes")}
            ledger.append((e.action, data))
        cells = [
            [
                {k: v for k, v in line["cells"].items() if k not in ("id", "by")}
                for line in job_of(w).payload["lines"]
            ]
            for w in Write.objects.select_related("job").order_by("message__position")
        ]
    return ledger, cells


@pytest.fixture
def card_calls() -> Iterator[list[str]]:
    calls: list[str] = []
    hook = confirming.on_card_change(lambda m: calls.append(m.pk))
    yield calls
    confirming.CARD_HOOKS.remove(hook)


def test_slack_confirm_of_saved_draft_matches_web(
    two_tenants: tuple[Seat, Seat], card_calls: list[str]
) -> None:
    web, slack = two_tenants
    for m in _paste(web, BATCH):
        with use_clock(FixedClock(T0 + timedelta(seconds=20))):
            assert web.client.post(web.url(f"m/{m.id}/"), _web_form(m)).status_code == 303
    by_slack = _paste(slack, BATCH)
    with use_clock(FixedClock(T0 + timedelta(seconds=20))), with_tenant(slack.tenant):
        assert [confirming.confirm_draft(m.pk, slack.user, via="slack") for m in by_slack] == [0, 0]

    assert _outcome(web) == _outcome(slack)
    ledger, cells = _outcome(slack)
    assert [a for a, _ in ledger] == ["pasted", "confirmed", "confirmed"]
    assert len(cells) == 2 and cells[0][0]["code"] == "M05"
    for seat, via in ((web, "web"), (slack, "slack")):
        with with_tenant(seat.tenant):
            confirmed = LedgerEntry.objects.filter(action="confirmed")
            assert {e.data["via"] for e in confirmed} == {via}
            assert set(Message.objects.values_list("state", flat=True)) == {"confirmed"}
    assert len(card_calls) == 4  # 웹 둘·Slack 둘 — 확인마다 카드 갱신 자리를 지난다


@pytest.mark.parametrize(
    ("text", "blank"),
    [
        ("점적 4롤", 1),  # 보낸 사람 없음 → 거래처 빈 칸
        ("[방순임] [오전 9:00] 비닐 20롤", 1),  # 「비닐」은 애매 — 품목 후보만 있고 비어 있다
    ],
)
def test_blank_or_vague_fields_are_counted_not_confirmed(
    two_tenants: tuple[Seat, Seat], card_calls: list[str], text: str, blank: int
) -> None:
    a, _ = two_tenants
    (m,) = _paste(a, text)
    with with_tenant(a.tenant):
        flow = flows.of(m)
        assert len(flow.missing(m)) == blank
        assert confirming.confirm_draft(m.pk, a.user, via="slack") == blank
        assert Message.objects.get().state == "pending"
        assert not LedgerEntry.objects.filter(action="confirmed").exists()
        assert not Write.objects.exists()
    assert card_calls == []
    # 웹에서 같은 초안 그대로 확인해도 같은 칸이 빈다.
    r = a.client.post(a.url(f"m/{m.id}/"), _web_form(m))
    assert r.status_code == 400


def test_ai_candidate_alone_is_still_blank(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    (m,) = _paste(a, "점적 4롤")
    with with_tenant(a.tenant):
        Message.objects.filter(pk=m.pk).update(ai={"customer": ["C001"]})  # AI 후보만
        assert confirming.confirm_draft(m.pk, a.user, via="slack") == 1
        assert Message.objects.get().state == "pending"


def test_decided_message_is_not_confirmed_twice(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    first, _second = _paste(a, BATCH)
    with with_tenant(a.tenant):
        assert confirming.confirm_draft(first.pk, a.user, via="slack") == 0
        with pytest.raises(confirming.AlreadyDecided):
            confirming.confirm_draft(first.pk, a.user, via="slack")
        assert LedgerEntry.objects.filter(action="confirmed").count() == 1


class Boom(Exception):
    pass


def test_failure_midway_leaves_nothing(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    first, _second = _paste(a, BATCH)

    def marks(m: Message) -> None:  # 카드 갱신 자리가 남기는 행(나중엔 Outbox 행)
        LedgerEntry.objects.create(action=LedgerEntry.Action.AI_SUGGESTED, message=m)

    def breaks(m: Message) -> None:
        raise Boom

    hooks = [confirming.on_card_change(marks), confirming.on_card_change(breaks)]
    try:
        with with_tenant(a.tenant):
            before = LedgerEntry.objects.count()
            with pytest.raises(Boom):
                confirming.confirm_draft(first.pk, a.user, via="slack")
            with pytest.raises(Boom):
                confirming.confirm(first.pk, _query(_web_form(first)), a.user, via="web")
            assert Message.objects.get(pk=first.pk).state == "pending"
            assert LedgerEntry.objects.count() == before
            assert not Write.objects.exists()
            assert not OrderLine.objects.exists()
    finally:
        for hook in hooks:
            confirming.CARD_HOOKS.remove(hook)


def _query(data: dict[str, Any]) -> QueryDict:
    q = QueryDict(mutable=True)
    for k, v in data.items():
        q.setlist(k, v if isinstance(v, list) else [v])
    return q
