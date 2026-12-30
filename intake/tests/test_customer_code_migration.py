"""있던 건·넘길 일의 거래처 코드 채우기(`intake.0018`, 명세 #239 7절 옮기기 5)."""

from __future__ import annotations

from collections.abc import Generator
from datetime import date
from typing import Any

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Tenant

from conftest import Executor
from intake.models import Handoff, Message

BEFORE = [("intake", "0017_proposal_ledger"), ("orders", "0003_drop_customer_columns")]
SCRUBBED = {"at": "2026-01-02", "kind": "order"}  # 보관 기한이 지난 초안


def _migrate(executor: MigrationExecutor, targets: list[tuple[str, str]] | None = None) -> None:
    executor.loader.build_graph()
    executor.migrate(targets or executor.loader.graph.leaf_nodes())


@pytest.fixture
def executor(transactional_db: None) -> Generator[MigrationExecutor]:
    run = Executor(connection)
    yield run
    _migrate(run)  # 마지막 판까지(뒤 시험의 표)


def _draft(code: str | None = None, sender: str = "", candidates: tuple[str, ...] = ()) -> Any:
    return {"sender": sender, "customer": {"code": code, "candidates": list(candidates)}}


# 건 이름 → (초안, 주문 줄의 거래처 코드들, 넘길 일 (넘길 곳, 이름), 기대 (건 코드, 넘길 일 코드))
CASES: dict[str, tuple[Any, list[str], tuple[str, str], tuple[str, str]]] = {
    "초안 코드": (_draft("C42"), [], ("경리", "아무개"), ("C42", "C42")),
    "초안 코드가 줄보다 먼저": (_draft("C42"), ["C7"], ("경리", ""), ("C42", "C42")),
    "지난 주문": (SCRUBBED, ["C7", "C7"], ("배차", ""), ("C7", "C7")),
    "지난 주문, 줄이 두 곳": (SCRUBBED, ["C7", "C8"], ("배차", ""), ("", "")),
    "지난 문의": ({"at": "2026-01-02", "kind": "inquiry"}, [], ("접수 확인", ""), ("", "")),
    "이름 하나": (_draft(), [], ("경리", "박농원 · 윗마을 · 010-0000-0001"), ("", "C1")),
    "이름 둘": (_draft(), [], ("경리", "김철수 · 010-0000-0002"), ("", "")),
    "이름 없음": (_draft(), [], ("경리", "없는이"), ("", "")),
    "보류, 후보 이름": (_draft(None, "박농", ("C1",)), [], ("보류", "박농원"), ("", "")),
    "보류, 보낸 사람": (_draft(None, "박농원"), [], ("보류", "다른 이름"), ("", "C1")),
    "지난 보류": ({"at": "2026-01-02"}, [], ("보류", ""), ("", "")),
    "새 거래처 대기": (_draft(), [""], ("상담팀", "박농원"), ("", "")),
}
CUSTOMERS = (("C1", "박농원"), ("C2", "김철수"), ("C3", "김철수"))


class Old:
    """옛 판의 DB 에 자료를 넣는다."""

    def __init__(self, executor: MigrationExecutor) -> None:
        executor.loader.build_graph()
        self.apps = executor.loader.project_state(BEFORE).apps

    def create(self, model: str, /, **fields: Any) -> Any:
        return self.apps.get_model(model).objects.create(**fields)

    def case(
        self,
        tenant: Tenant,
        draft: Any,
        lines: list[str],
        handoff: tuple[str, str],
        *,
        spec: dict[str, str] | None = None,
    ) -> str:
        paste = self.create(
            "intake.Paste", tenant_id=tenant.pk, flow="orders", text="", spec=spec or {}
        )
        message = self.create(
            "intake.Message", tenant_id=tenant.pk, paste=paste, position=0, text="", draft=draft
        )
        for i, code in enumerate(lines):
            self.create(
                "orders.OrderLine",
                tenant_id=tenant.pk,
                ref=f"{message.pk}-{i}",
                message=message,
                received_on=date(2026, 1, 2),
                source="카톡",
                customer_code=code,
                customer_name="",
                code="M01",
                qty=1,
                unit="포",
            )
        to, customer = handoff
        self.create(
            "intake.Handoff", tenant_id=tenant.pk, message=message,
            to=to, customer=customer, text="", reason="",
        )  # fmt: skip
        return str(message.pk)


Seeded = tuple[Tenant, Tenant, dict[str, str]]


@pytest.fixture
def seeded(executor: MigrationExecutor) -> Seeded:
    """`a` 는 거래처 셋과 위의 건들, `b` 는 같은 이름의 거래처가 없는 다른 고객사."""
    a, b = (Tenant.objects.create(slug=s, name=s) for s in ("al", "br"))
    _migrate(executor, BEFORE)
    old = Old(executor)
    for code, name in CUSTOMERS:
        old.create("orders.Customer", tenant_id=a.pk, code=code, name=name)
    ids = {
        key: old.case(a, draft, lines, handoff) for key, (draft, lines, handoff, _) in CASES.items()
    }
    ids["남의 거래처 이름"] = old.case(b, _draft(), [], ("경리", "박농원"))
    configured = {"sender": "", "customer": "박농원"}  # DB 업무의 칸 이름이 겹쳐도 코드가 아니다
    ids["다른 업무"] = old.case(a, configured, [], ("보류", ""), spec={"key": "cs"})
    return a, b, ids


def _codes(tenant: Tenant, message_id: str) -> tuple[str, str]:
    with with_tenant(tenant):
        return (
            Message.objects.get(pk=message_id).customer_code,
            Handoff.objects.get(message_id=message_id).customer_code,
        )


def test_old_messages_and_handoffs_get_their_customer_code(
    executor: MigrationExecutor, seeded: Seeded
) -> None:
    a, b, ids = seeded
    _migrate(executor)
    assert {key: _codes(a, ids[key]) for key in CASES} == {k: v[3] for k, v in CASES.items()}
    assert _codes(b, ids["남의 거래처 이름"]) == ("", "")
    assert _codes(a, ids["다른 업무"]) == ("", "")
