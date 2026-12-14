"""부르는 말 제안: 올리기는 일감만 남기고, 새 코드에만 한 번 묻는다. 제공자는 가짜다."""

from __future__ import annotations

import json
from typing import Any

import pytest
from sandcorp_kit.ai.llm import LlmResponse, Usage
from sandcorp_kit.ai.providers import FakeProvider
from sandcorp_kit.ai.slots import llm_provider
from sandcorp_kit.core import shutdown, worker
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Outbox

from accounts.testing import Seat, seat
from intake.models import FlowSettings, LedgerEntry
from orders import reference, suggest
from orders.models import Word

PRODUCTS = [{"code": "W1", "name": "흰 비닐", "spec": "1.2m", "unit": "롤", "price": 31000}]
SAID = {
    "words": [
        {"code": "W1", "said": ["하얀거", "흰비닐", "가" * 41]},
        {"code": "X9", "said": ["몰라"]},
    ]
}


@pytest.fixture
def who(db: None) -> Seat:
    return seat("alpha")


def _fake(answer: dict[str, Any]) -> FakeProvider:
    text = json.dumps(answer, ensure_ascii=False)
    return FakeProvider().script(
        LlmResponse(text=text, usage=Usage(input=10, output=10), model="m", json=answer)
    )


def _upload(who: Seat, part: str, rows: list[dict[str, Any]]) -> None:
    with with_tenant(who.tenant):
        reference.replace_part(part, rows)


def _words(who: Seat) -> list[tuple[str, str, str]]:
    with with_tenant(who.tenant):
        found = Word.objects.filter(source="ai").order_by("kind", "word")
        return [(w.kind, w.word, w.code) for w in found]


def _jobs() -> list[dict[str, Any]]:
    return [r.payload for r in Outbox.objects.filter(topic=suggest.TOPIC).order_by("created_at")]


def test_new_codes_are_asked_once(who: Seat) -> None:
    fake = _fake(SAID)
    with llm_provider.override({"fake": fake}):
        _upload(who, "products", PRODUCTS)
        worker.run_once("test")
    assert _words(who) == [("item", "하얀거", "W1")]  # 기준 이름·긴 말·안 물은 코드는 뺀다
    sent = fake.requests[0].messages[0].content
    assert "W1 흰 비닐 1.2m 롤" in sent and "31000" not in sent
    with with_tenant(who.tenant):
        assert LedgerEntry.objects.filter(action=LedgerEntry.Action.AI_SUGGESTED).count() == 1
    _upload(who, "products", PRODUCTS)  # 이미 있는 코드
    assert len(_jobs()) == 1
    _upload(who, "products", [*PRODUCTS, {"code": "F1", "name": "석회고토", "unit": "포"}])
    assert [j["codes"] for j in _jobs()] == [["W1"], ["F1"]]
    _upload(who, "customers", [{"code": "C1", "name": "한들농원", "phone": "010-0000-1001"}])
    assert [j["kind"] for j in _jobs()] == ["item", "item", "customer"]


@pytest.mark.parametrize("off", ["disabled", "broken"])
def test_upload_finishes_without_ai(who: Seat, off: str) -> None:
    with with_tenant(who.tenant):
        if off == "disabled":
            FlowSettings.objects.create(flow="orders", ai_enabled=False)
    with llm_provider.override({"fake": FakeProvider()}):
        _upload(who, "products", PRODUCTS)
        _upload(who, "customers", [{"code": "C1", "name": "한들농원"}])
        worker.run_once("test")
    with with_tenant(who.tenant):
        assert len(reference.current().products) == 1
    assert _words(who) == []
    assert len(_jobs()) == (0 if off == "disabled" else 2)


def test_cut_before_the_ledger_line_still_records_the_cost(
    who: Seat, monkeypatch: pytest.MonkeyPatch
) -> None:
    def cut(**_: object) -> None:
        raise shutdown.Interrupted

    fake = _fake(SAID)
    with llm_provider.override({"fake": fake}):
        _upload(who, "products", PRODUCTS)
        with monkeypatch.context() as patch, pytest.raises(shutdown.Interrupted):
            patch.setattr(LedgerEntry.objects, "create", cut)
            worker.run_once("test")
        shutdown.reset()
        worker.run_once("test")  # 새 worker — 답은 다시 묻지 않고 원장 줄을 남긴다
    assert len(fake.requests) == 1
    assert _words(who) == [("item", "하얀거", "W1")]
    with with_tenant(who.tenant):
        assert LedgerEntry.objects.filter(action=LedgerEntry.Action.AI_SUGGESTED).count() == 1
