"""`proposals` 첫 마이그레이션 되돌리기·올리기. `intake.0017` 은 선택지만 바꿔 SQL 이 없다."""

from __future__ import annotations

from collections.abc import Generator

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

TABLES = {"proposals_customerproposal", "proposals_proposalmessage"}


@pytest.fixture
def rolled_back(transactional_db: None) -> Generator[MigrationExecutor]:
    executor = MigrationExecutor(connection)
    executor.migrate([("proposals", None)])
    executor.loader.build_graph()
    yield executor
    executor.loader.build_graph()
    executor.migrate(executor.loader.graph.leaf_nodes())  # 마지막 판까지(뒤 시험의 표)


def test_rolls_back_and_forward(rolled_back: MigrationExecutor) -> None:
    assert not TABLES & set(connection.introspection.table_names())
    rolled_back.migrate([("proposals", "0001_initial")])
    assert set(connection.introspection.table_names()) >= TABLES
