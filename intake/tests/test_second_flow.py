"""틀이 주문에 묶여 있지 않은지: 시험에서만 쓰는 둘째 흐름(견적 요청 접수, 칸 둘, 출력 없음)으로
붙여넣기 → 확인할 건 → 확인 → 쓰기 상태 → 원장을 돈다. 화면 틀(메뉴·칸)도 같은 틀로 그려진다.
"""

from collections.abc import Iterator, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from django.contrib.auth.base_user import AbstractBaseUser
from django.http import QueryDict
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant

from accounts.testing import Seat
from axhelper.excel import FakeExcel, SheetMap
from axhelper.loop import Helper
from connector.fake_helper import LocalServer
from connector.models import Write
from connector.testing import bind
from intake import flows
from intake.models import FlowDef, FlowSettings, LedgerEntry, Message

T0 = datetime(2026, 4, 14, 0, 0, tzinfo=UTC)


class QuoteFlow(flows.Flow):
    key = "quotes"
    label = "견적 요청 접수"
    kinds = {"quote": "견적"}  # noqa: RUF012
    fields = (flows.Field("who", "요청한 곳"), flows.Field("what", "견적 품목", long=True))
    noun = "요청"
    sheets = ("quotes",)
    write_sheet = "quotes"
    write_label = "견적장부"

    def drafts(self, text: str, today: str) -> list[tuple[str, dict[str, Any]]]:
        out = []
        for line in filter(None, (x.strip() for x in text.splitlines())):
            who, _, what = line.partition(":")
            draft = {"sender": who.strip(), "at": "", "kind": "quote", "text": line}
            out.append((line, draft | {"who": who.strip(), "what": what.strip()}))
        return out

    def confirm(self, message: Message, post: QueryDict, by: AbstractBaseUser) -> flows.Confirmed:
        values = {f.name: str(post.get(f.name, "")).strip() for f in self.fields}
        empty = [{"field": f.name, "msg": f.label} for f in self.fields if not values[f.name]]
        if empty:
            raise flows.Missing(empty)
        message.draft = {**message.draft, **values}
        return flows.Confirmed(data=values, writes=[message.pk])

    def write_rows(self, ids: Sequence[str]) -> list[dict[str, Any]]:
        rows = Message.objects.filter(pk__in=ids)
        cells = ("who", "what")
        return [{"id": m.pk, "cells": {c: m.draft[c] for c in cells}} for m in rows]


@pytest.fixture
def quotes(two_tenants: tuple[Seat, Seat]) -> Iterator[Seat]:
    flows.register(QuoteFlow())
    yield two_tenants[0]
    flows.unregister("quotes")


def _frame(a: Seat, b: Seat, who: str, what: str, *, parsed: bool, tab: str) -> None:
    """견적 요청 업무(`w/quotes/`)로 붙여넣기 → 확인할 건 → 확인 → 쓰기 상태 → 원장."""
    with use_clock(FixedClock(T0)):
        assert (
            a.client.post(a.url("w/quotes/"), {"text": "한빛상사: 관수 호스 200m"}).status_code
            == 303
        )
    with with_tenant(a.tenant):
        m = Message.objects.get()
    assert m.paste.flow == "quotes"

    inbox = a.client.get(a.url("w/quotes/")).content.decode()
    if parsed:
        assert f'name="{who}" value="한빛상사"' in inbox
    assert f'<textarea id="{m.id}-{what}" name="{what}"' in inbox  # 긴 칸은 여러 줄
    nav = inbox[inbox.index('aria-label="주요 메뉴"') : inbox.index("</nav>")]
    for label in ("확인할 건", "쓰기 상태", "넘길 일", "직원·AI 한도"):  # 틀의 자리
        assert f'<span class="sc-sidenav-label">{label}</span>' in nav
    assert "배차표" not in inbox and "단가 확인 필요" not in inbox  # 출력물·확인 필요 보기 없음
    assert "견적 요청 접수 흐름" in inbox

    r = a.client.post(a.url(f"m/{m.id}/"), {"action": "confirm", who: "한빛상사", what: ""})
    assert r.status_code == 400 and "빈 칸: 견적 품목" in r.content.decode()
    with use_clock(FixedClock(T0 + timedelta(seconds=30))):
        form = {"action": "confirm", who: "한빛상사", what: "관수 호스 200m"}
        r = a.client.post(a.url(f"m/{m.id}/"), form)
        assert r.status_code == 303 and r["Location"] == a.url("w/quotes/")

    sheet = SheetMap(tab="견적장부", id_col="A", columns={who: "B", what: "C"}, fill_ids=True)
    bind(a.tenant, {"quotes": sheet})
    excel = FakeExcel({"견적장부": {1: {"A": "id", "B": "요청한 곳", "C": "견적 품목"}}})
    helper = Helper(LocalServer(a.tenant), excel, {"quotes": sheet})
    with use_clock(FixedClock(T0 + timedelta(minutes=1))):
        helper.send_snapshots()
        assert helper.tick() == 1
    saved = [x for n, x in excel.saved["견적장부"].items() if n > 1]
    assert [(x["A"], x["B"], x["C"]) for x in saved] == [(m.id, "한빛상사", "관수 호스 200m")]

    with with_tenant(a.tenant):
        assert Write.objects.get().status == "done"
        actions = list(LedgerEntry.objects.order_by("at", "pk").values_list("action", flat=True))
        assert actions == ["pasted", "confirmed", "write_done"]
        confirmed = LedgerEntry.objects.get(action="confirmed")
        assert confirmed.data[who] == "한빛상사" and confirmed.data["writes"] == [m.id]
    with use_clock(FixedClock(T0 + timedelta(minutes=2))):  # 완료는 그날 것만 보인다
        writes = a.client.get(a.url("w/quotes/writes/")).content.decode()
    assert 'ax-dot">완료</span>' in writes and tab in writes
    assert "확인할" in a.client.get(a.url("w/quotes/")).content.decode()
    assert "없습니다" in a.client.get(a.url("w/quotes/")).content.decode()
    with with_tenant(b.tenant):
        assert not Message.objects.exists()


def test_quote_flow_runs_through_the_frame(quotes: Seat, two_tenants: tuple[Seat, Seat]) -> None:
    _frame(*two_tenants, "who", "what", parsed=True, tab="견적장부")


def test_config_flow_runs_through_the_same_frame(two_tenants: tuple[Seat, Seat]) -> None:
    """같은 판을 DB 업무 정의(`ConfigFlow`)로: 칸 이름표 f1·f2, 엑셀로 쓴다."""
    a, b = two_tenants
    with with_tenant(a.tenant):
        FlowDef.objects.create(
            key="quotes",
            name="견적 요청 접수",
            source="paste",
            target="excel",
            fields=[
                {"id": "f1", "name": "요청한 곳", "type": "short", "values": []},
                {"id": "f2", "name": "견적 품목", "type": "long", "values": []},
            ],
        )
        FlowSettings.objects.create(flow="quotes", enabled=True, ai_enabled=False)
    _frame(a, b, "f1", "f2", parsed=False, tab="견적 요청 접수")
    assert b.client.get(b.url("w/quotes/")).status_code == 404  # 다른 테넌트 정의는 없다


def _counts(page: str) -> tuple[str, str]:
    line = page[page.index("오늘 확인") :].split("</p>", 1)[0]
    nums = [part.split("</span>", 1)[0] for part in line.split('ax-mono">')[1:]]
    return nums[0], nums[1]


def test_inbox_counts_only_its_own_flow(quotes: Seat) -> None:
    """업무가 둘인 테넌트: 견적에서 확인한 건(쓰기 대기)은 주문 확인함 셈에 섞이지 않는다."""
    a = quotes
    with use_clock(FixedClock(T0)):
        assert a.client.post(a.url("w/quotes/"), {"text": "한빛상사: 호스"}).status_code == 303
        with with_tenant(a.tenant):
            m = Message.objects.get()
        form = {"action": "confirm", "who": "한빛상사", "what": "호스"}
        assert a.client.post(a.url(f"m/{m.id}/"), form).status_code == 303
        with with_tenant(a.tenant):
            assert Write.objects.get().status == "waiting"
        assert _counts(a.client.get(a.url("w/quotes/")).content.decode()) == ("1", "1")
        assert _counts(a.client.get(a.url("w/orders/")).content.decode()) == ("0", "0")
