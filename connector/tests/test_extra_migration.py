"""거래처 고정 칸 → 추가 칸 마이그레이션(`connector.0009`)과 되돌리기."""

from __future__ import annotations

from collections.abc import Generator
from dataclasses import dataclass
from typing import Any

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Tenant

from connector.models import ColumnMap, SheetBinding, Snapshot, SnapshotRow
from orders.models import Customer

# 멈춤 방지 10초는 본문에만 — 파일만 돌리면 첫 시험 setup 에 시험 DB 만들기(약 6초)가 붙는다.
pytestmark = pytest.mark.timeout(10, func_only=True)

BEFORE = [
    ("connector", "0007_header_job"),
    ("orders", "0001_initial"),
    ("intake", "0017_proposal_ledger"),
]
# 앞으로는 잎 판이 아니라 여기까지만 간다 — 판마다 테넌트에 이어진 모형을 모두 다시 그려, 뒤에
# 판이 쌓일수록 시험 CPU 가 는다.
MOVED = [("connector", "0009_move_customer_columns"), ("orders", "0003_drop_customer_columns")]
CODED = [*MOVED, ("intake", "0018_customer_code")]  # 건·넘길 일의 거래처 코드 칸까지
LONG = "영업 담당자 이름" * 8  # 58자를 넘는 장부 머리


class _Executor(MigrationExecutor):
    """되돌릴 판을 전체 계획의 뒤에 둔다.

    Django 는 첫 되돌릴 판 뒤의 판을 모두(되돌리지 않는 앱·kit 까지) 모형을 그린 채 다시 재생한다.
    되돌릴 판에는 남는 판이 기대지 않으므로 뒤로 보내도 순서가 맞다.
    """

    def _migrate_all_backwards(self, plan: Any, full_plan: Any, fake: bool) -> Any:
        undone = {migration for migration, _ in plan}
        late = sorted(full_plan, key=lambda step: step[0] in undone)
        return super()._migrate_all_backwards(plan, late, fake)  # type: ignore[misc]


def _migrate(executor: MigrationExecutor, targets: list[tuple[str, str]] | None = None) -> None:
    executor.loader.build_graph()
    executor.migrate(targets or executor.loader.graph.leaf_nodes())


@pytest.fixture
def executor(transactional_db: None) -> Generator[MigrationExecutor]:
    run = _Executor(connection)
    yield run
    _migrate(run)  # 마지막 판까지(뒤 시험의 표)


@dataclass
class Old:
    """옛 판의 DB 에 자료를 넣고 읽는다."""

    apps: Any

    def model(self, app: str, name: str) -> Any:
        return self.apps.get_model(app, name).objects

    def binding(self, tenant: Tenant, kind: str, version: int) -> None:
        self.model("connector", "SheetBinding").create(
            tenant_id=tenant.pk, kind=kind, tab=kind, id_col="A", version=version
        )

    def column(
        self, tenant: Tenant, column: str, field: str, header: str, *, confirmed: bool = True
    ) -> None:
        self.model("connector", "ColumnMap").create(
            tenant_id=tenant.pk,
            kind="customers",
            column=column,
            header=header,
            model_field=field,
            source="admin" if confirmed else "ai",
            confirmed_at=now() if confirmed else None,
        )

    def snapshot(self, tenant: Tenant, sheet: str, values: dict[str, str]) -> None:
        snapshot = self.model("connector", "Snapshot").create(
            tenant_id=tenant.pk, sheet=sheet, read_at=now(), digest="d", row_count=1
        )
        self.model("connector", "SnapshotRow").create(
            tenant_id=tenant.pk, snapshot=snapshot, row=2, key="C1", values=values
        )

    def customer(self, tenant: Tenant, code: str, **fields: str) -> None:
        self.model("orders", "Customer").create(tenant_id=tenant.pk, code=code, name=code, **fields)


def _old(executor: MigrationExecutor) -> Old:
    executor.loader.build_graph()
    return Old(executor.loader.project_state(BEFORE).apps)


VALUES = {"kind": "농가", "village": "솔내읍", "sales": "배성호"}


@pytest.fixture
def seeded(executor: MigrationExecutor) -> tuple[Tenant, Tenant, Tenant]:
    """`ledger` 머리 있는 맞춤, `clash` 머리가 비거나 겹치는 맞춤, `loose` 확인한 맞춤 없음."""
    ledger, clash, loose = (Tenant.objects.create(slug=s, name=s) for s in ("lg", "cl", "ls"))
    _migrate(executor, BEFORE)
    old = _old(executor)

    old.binding(ledger, "customers", 2)
    old.binding(ledger, "orders", 5)
    old.column(ledger, "B", "name", "상호")
    old.column(ledger, "C", "kind", "  거래 구분  ")
    old.column(ledger, "D", "village", "마을명")
    old.column(ledger, "E", "sales", LONG)
    old.snapshot(ledger, "customers", {"name": "박말순"} | VALUES)
    old.snapshot(ledger, "orders", {"kind": "그대로"})
    old.customer(ledger, "C1", **VALUES)
    old.customer(ledger, "C2")

    old.binding(clash, "customers", 1)
    old.column(clash, "C", "kind", "담당영업")
    old.column(clash, "D", "village", "")
    old.column(clash, "E", "sales", "마을")
    old.snapshot(clash, "customers", VALUES)
    old.customer(clash, "C1", **VALUES)

    old.binding(loose, "customers", 0)
    old.column(loose, "C", "village", "마을명", confirmed=False)
    old.customer(loose, "C1", **VALUES)
    return ledger, clash, loose


def _columns(tenant: Tenant) -> dict[str, tuple[str, str]]:
    with with_tenant(tenant):
        found = ColumnMap.objects.filter(kind="customers")
        return {m.column: (m.model_field, m.migrated_from) for m in found}


def _versions(tenant: Tenant) -> dict[str, int]:
    with with_tenant(tenant):
        return dict(SheetBinding.objects.values_list("kind", "version"))


def _snapshot(tenant: Tenant, sheet: str = "customers") -> dict[str, str]:
    with with_tenant(tenant):
        return dict(SnapshotRow.objects.get(snapshot__sheet=sheet).values)


def _extra(tenant: Tenant, code: str = "C1") -> dict[str, str]:
    with with_tenant(tenant):
        return dict(Customer.objects.get(code=code).extra)


def test_old_columns_move_to_extra(
    executor: MigrationExecutor, seeded: tuple[Tenant, Tenant, Tenant]
) -> None:
    ledger, clash, loose = seeded
    _migrate(executor, MOVED)

    cut = LONG[:58]
    assert _columns(ledger) == {
        "B": ("name", ""),
        "C": ("extra:거래 구분", "kind"),
        "D": ("extra:마을명", "village"),
        "E": (f"extra:{cut}", "sales"),
    }
    assert _versions(ledger) == {"customers": 6, "orders": 5}
    assert _snapshot(ledger) == {
        "name": "박말순",
        "extra:거래 구분": "농가",
        "extra:마을명": "솔내읍",
        f"extra:{cut}": "배성호",
    }
    assert _snapshot(ledger, "orders") == {"kind": "그대로"}
    assert _extra(ledger) == {"거래 구분": "농가", "마을명": "솔내읍", cut: "배성호"}
    assert _extra(ledger, "C2") == {}

    # 빈 머리는 기본 이름, 겹치면 기본 이름, 그것도 겹치면 「 2」
    assert _columns(clash) == {
        "C": ("extra:담당영업", "kind"),
        "D": ("extra:마을", "village"),
        "E": ("extra:담당영업 2", "sales"),
    }
    assert _versions(clash) == {"customers": 2}
    assert _extra(clash) == {"담당영업": "농가", "마을": "솔내읍", "담당영업 2": "배성호"}

    # 확인 전 제안은 맞춤이 되지 않는다
    assert _columns(loose) == {}
    assert _versions(loose) == {"customers": 0}
    assert _extra(loose) == {"구분": "농가", "마을": "솔내읍", "담당영업": "배성호"}


def _deployed(
    tenant: Tenant,
    versions: dict[str, int],
    columns: list[tuple[str, str, str, str]],  # (열, 모형 칸, 옛 칸, 역할)
    extra: dict[str, str],
) -> None:
    """올린 뒤의 자료: 맞춤, 거래처 C1 과 그 사본 줄."""
    with with_tenant(tenant):
        for kind, version in versions.items():
            SheetBinding.objects.create(kind=kind, tab=kind, id_col="A", version=version)
        for column, field, migrated_from, role in columns:
            ColumnMap.objects.create(
                kind="customers",
                column=column,
                model_field=field,
                migrated_from=migrated_from,
                role=role,
                source=ColumnMap.Source.ADMIN,
                confirmed_at=now(),
            )
        Customer.objects.create(code="C1", name="박말순", extra=extra)
        if columns:
            snapshot = Snapshot.objects.create(sheet="customers", read_at=now(), digest="d")
            values = {"name": "박말순"} | {f"extra:{k}": v for k, v in extra.items()}
            SnapshotRow.objects.create(snapshot=snapshot, row=2, key="C1", values=values)


@pytest.fixture
def rolled_back(executor: MigrationExecutor) -> tuple[Tenant, Tenant, Tenant]:
    """`ledger` 는 올린 뒤 담당 칸의 열을 바꿔 다시 확인하고(F), 새 추가 칸(G)과 역할을 두고, 옛
    길이를 넘는 값이 들어왔다. `clash` 는 옮긴 그대로, `loose` 는 거래처 맞춤이 없다."""
    ledger, clash, loose = (Tenant.objects.create(slug=s, name=s) for s in ("lg", "cl", "ls"))
    cut = LONG[:58]
    _deployed(
        ledger,
        {"customers": 6, "orders": 5},
        [
            ("B", "name", "", ""),
            ("C", "extra:거래 구분", "kind", ""),
            ("D", "extra:마을명", "village", ColumnMap.Role.TWIN),
            ("F", f"extra:{cut}", "", ""),
            ("G", "extra:담당영업", "", ColumnMap.Role.OWNER),
        ],
        {"거래 구분": "가" * 40, "마을명": "나" * 120, cut: "배성호", "담당영업": "새 값"},
    )
    _deployed(
        clash,
        {"customers": 2},
        [
            ("B", "name", "", ""),
            ("C", "extra:담당영업", "kind", ""),
            ("D", "extra:마을", "village", ""),
            ("E", "extra:담당영업 2", "sales", ""),
        ],
        {"담당영업": "농가", "마을": "솔내읍", "담당영업 2": "배성호"},
    )
    _deployed(loose, {}, [], {"구분": "농가", "마을": "솔내읍", "담당영업": "배성호"})
    _migrate(executor, BEFORE)
    return ledger, clash, loose


def test_rollback_restores_old_columns(
    executor: MigrationExecutor, rolled_back: tuple[Tenant, Tenant, Tenant]
) -> None:
    ledger, clash, loose = rolled_back
    old = _old(executor)

    def maps(tenant: Tenant) -> dict[str, str]:
        found = old.model("connector", "ColumnMap").filter(tenant_id=tenant.pk)
        return dict(found.values_list("column", "model_field"))

    def versions(tenant: Tenant) -> dict[str, int]:
        found = old.model("connector", "SheetBinding").filter(tenant_id=tenant.pk)
        return dict(found.values_list("kind", "version"))

    def snapshot(tenant: Tenant) -> dict[str, str]:
        found = old.model("connector", "SnapshotRow")
        return dict(found.get(tenant_id=tenant.pk, snapshot__sheet="customers").values)

    def customer(tenant: Tenant) -> tuple[str, str, str]:
        found = old.model("orders", "Customer").get(tenant_id=tenant.pk, code="C1")
        return found.kind, found.village, found.sales

    # 머리 이름 줄도 옛 칸으로. 열을 바꾼 줄(F)과 새 추가 칸(G)은 맞추지 않음이고 값이 빠진다.
    # 긴 값은 옛 길이로. 판은 다시 오른다.
    assert maps(ledger) == {"B": "name", "C": "kind", "D": "village", "F": "", "G": ""}
    assert versions(ledger) == {"customers": 7, "orders": 5}
    assert snapshot(ledger) == {"name": "박말순", "kind": "가" * 32, "village": "나" * 100}
    assert customer(ledger) == ("가" * 32, "나" * 100, "")

    assert maps(clash) == {"B": "name", "C": "kind", "D": "village", "E": "sales"}
    assert versions(clash) == {"customers": 3}
    assert snapshot(clash) == {"name": "박말순"} | VALUES
    assert customer(clash) == ("농가", "솔내읍", "배성호")

    assert customer(loose) == ("농가", "솔내읍", "배성호")


def _columns_of(table: str) -> set[str]:
    with connection.cursor() as c:
        found = connection.introspection.get_table_description(c, table)
    return {col.name for col in found}


def _customer_columns() -> set[str]:
    return _columns_of("orders_customer")


def _coded() -> list[bool]:
    """건·넘길 일에 거래처 코드 칸이 있나."""
    return ["customer_code" in _columns_of(t) for t in ("intake_message", "intake_handoff")]


@pytest.fixture
def emptied(executor: MigrationExecutor) -> MigrationExecutor:
    """전체를 적용한 빈 DB 를 `connector.0007`·`orders.0001`·`intake.0017` 까지 되돌린다."""
    _migrate(executor, BEFORE)
    return executor


def test_empty_database_rolls_back_and_forward(emptied: MigrationExecutor) -> None:
    assert {"kind", "village", "sales"} <= _customer_columns()
    assert not {"extra", "address"} & _customer_columns()
    assert _coded() == [False, False]
    _migrate(emptied, CODED)
    assert _coded() == [True, True]
    assert {"extra", "address"} <= _customer_columns()
    assert not {"kind", "village", "sales"} & _customer_columns()
