"""`connector.0011`: 기존 사본은 「도우미」, 되돌리면 열이 빠지고 사본은 남는다."""

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from sandcorp_kit.core.models import Tenant

BEFORE = [("connector", "0010_ledger_file")]
AFTER = [("connector", "0011_snapshot_source")]


def _migrate(targets: list[tuple[str, str]]) -> None:
    MigrationExecutor(connection).migrate(targets)


def _query(sql: str, *params: int | str) -> list[tuple[object, ...]]:
    with connection.cursor() as cursor:
        cursor.execute(sql, params)
        return list(cursor.fetchall())


@pytest.mark.django_db(transaction=True)
def test_old_snapshots_become_helper_and_the_change_rolls_back() -> None:
    tenant = Tenant.objects.create(slug="alpha", name="alpha 상사")
    try:
        _migrate(BEFORE)
        # 옛 코드가 넣는 꼴 — 새 열을 모른다.
        insert = (
            "INSERT INTO connector_snapshot (tenant_id, sheet, read_at, digest, row_count)"
            " VALUES (%s, %s, now(), 'd', 0) RETURNING id"
        )
        _query(insert, tenant.pk, "customers")
        _migrate(AFTER)
        _query(insert, tenant.pk, "products")  # 겹쳐 배포: 옛 코드의 새 줄
        assert _query(
            "SELECT sheet, source, uploaded_by_id FROM connector_snapshot ORDER BY 1"
        ) == [
            ("customers", "helper", None),
            ("products", "helper", None),
        ]
        _migrate(BEFORE)
        assert _query("SELECT count(*) FROM connector_snapshot") == [(2,)]
    finally:
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())
