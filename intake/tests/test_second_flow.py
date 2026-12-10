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
from intake import flows
from intake.models import FlowSettings, LedgerEntry, Message

T0 = datetime(2026, 4, 14, 0, 0, tzinfo=UTC)
QUOTES = SheetMap(tab="견적장부", id_col="A", columns={"who": "B", "what": "C"}, fill_ids=True)


class QuoteFlow(flows.Flow):
    key = "quotes"
    label = "견적 요청 접수"
    kinds = {"quote": "견적"}  # noqa: RUF012
    fields = (flows.Field("who", "요청한 곳"), flows.Field("what", "견적 품목", long=True))
    noun = "요청"
    sheets = {"quotes": "견적장부"}  # noqa: RUF012
    write_sheet = "quotes"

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
    a, _ = two_tenants
    with with_tenant(a.tenant):
        settings = FlowSettings.current()
        settings.flow = "quotes"
        settings.save()
    yield a
    flows.unregister("quotes")


def test_quote_flow_runs_through_the_frame(quotes: Seat, two_tenants: tuple[Seat, Seat]) -> None:
    a, b = two_tenants
    with use_clock(FixedClock(T0)):
        assert a.client.post(a.url(), {"text": "한빛상사: 관수 호스 200m"}).status_code == 303
    with with_tenant(a.tenant):
        m = Message.objects.get()
    assert m.paste.flow == "quotes"

    inbox = a.client.get(a.url()).content.decode()
    assert 'name="who" value="한빛상사"' in inbox
    assert f'<textarea id="{m.id}-what" name="what"' in inbox  # 긴 칸은 여러 줄
    nav = inbox[inbox.index('aria-label="주요 메뉴"') : inbox.index("</nav>")]
    for label in ("확인할 건", "쓰기 상태", "넘길 일", "설정"):  # 틀의 자리
        assert f'<span class="sc-sidenav-label">{label}</span>' in nav
    assert "배차표" not in inbox and "단가 확인 필요" not in inbox  # 출력물·확인 필요 보기 없음
    assert "견적 요청 접수 흐름" in inbox

    r = a.client.post(a.url(f"m/{m.id}/"), {"action": "confirm", "who": "한빛상사", "what": ""})
    assert r.status_code == 400 and "빈 칸: 견적 품목" in r.content.decode()
    with use_clock(FixedClock(T0 + timedelta(seconds=30))):
        form = {"action": "confirm", "who": "한빛상사", "what": "관수 호스 200m"}
        assert a.client.post(a.url(f"m/{m.id}/"), form).status_code == 303

    excel = FakeExcel({"견적장부": {1: {"A": "id", "B": "요청한 곳", "C": "견적 품목"}}})
    helper = Helper(LocalServer(a.tenant), excel, {"quotes": QUOTES})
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
        assert confirmed.data["who"] == "한빛상사" and confirmed.data["writes"] == [m.id]
    with use_clock(FixedClock(T0 + timedelta(minutes=2))):  # 완료는 그날 것만 보인다
        writes = a.client.get(a.url("writes/")).content.decode()
    assert 'ax-dot">완료</span>' in writes and "견적장부" in writes
    assert "확인할 요청이 없습니다" in a.client.get(a.url()).content.decode()
    with with_tenant(b.tenant):
        assert not Message.objects.exists() and FlowSettings.current().flow != "quotes"
