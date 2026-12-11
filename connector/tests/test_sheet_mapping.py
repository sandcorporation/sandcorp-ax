"""장부 맞춤: 확인된 종류의 사본만 받고, 맞춘 칸만 남기고, 도우미 설정에서 한 번 옮긴다."""

import json
from collections.abc import Generator
from pathlib import Path

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import InvalidArgs

from accounts.testing import Seat
from connector import mapping, snapshots
from connector.models import ColumnMap, SheetBinding, SnapshotRow
from orders import reference

ROWS = [{"row": 2, "id": "C001", "values": {"name": "박말순", "phone": "010", "memo": "외상"}}]


def _binding(version: int) -> None:
    SheetBinding.objects.create(kind="customers", tab="거래처", id_col="A", version=version)


def _column(column: str, model_field: str, *, confirmed: bool = True) -> None:
    ColumnMap.objects.create(
        kind="customers",
        column=column,
        model_field=model_field,
        source=ColumnMap.Source.ADMIN if confirmed else ColumnMap.Source.AI,
        confirmed_at=now() if confirmed else None,
    )


def test_snapshot_needs_a_confirmed_binding(two_tenants: tuple[Seat, Seat]) -> None:
    a, b = two_tenants
    with with_tenant(a.tenant):
        with pytest.raises(InvalidArgs):
            snapshots.receive("customers", "h", ROWS)
        _binding(0)  # 확인 전
        with pytest.raises(InvalidArgs):
            snapshots.receive("customers", "h", ROWS)
        SheetBinding.objects.update(version=1)
        assert not snapshots.receive("customers", "h", ROWS).unchanged
        assert snapshots.receive("customers", "h", None).unchanged
    with with_tenant(b.tenant), pytest.raises(InvalidArgs):  # 남의 맞춤은 내 것이 아니다
        snapshots.receive("customers", "h", ROWS)


def test_unmapped_ledger_columns_are_ignored(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    with with_tenant(a.tenant):
        _binding(1)
        _column("B", "name")
        _column("C", "phone", confirmed=False)  # AI 제안은 확인 전까지 맞춤이 아니다
        _column("D", "")  # 맞추지 않음
        snapshots.receive("customers", "h", ROWS)
        assert SnapshotRow.objects.get().values == {"name": "박말순"}
        assert [(c.name, c.phone) for c in reference.current().customers] == [("박말순", "")]


CONFIG = {
    "workbook": "orders.xlsx",
    "sheets": {
        "customers": {
            "tab": "거래처",
            "id_col": "a",
            "columns": {"name": "B", "village": "C", "memo": "D"},
            "header_row": 2,
        },
        "quotes": {"tab": "견적장부", "id_col": "A", "columns": {"f1": "B"}},
    },
}


def _state() -> tuple[list[tuple[object, ...]], list[tuple[object, ...]]]:
    bindings = SheetBinding.objects.order_by("kind").values_list(
        "kind", "tab", "id_col", "header_row", "version"
    )
    columns = ColumnMap.objects.order_by("kind", "column").values_list(
        "kind", "column", "model_field", "source", "confirmed_at", "confirmed_by"
    )
    return list(bindings), list(columns)


def test_import_command_fills_once_and_never_overwrites(
    two_tenants: tuple[Seat, Seat], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    a, b = two_tenants
    path = tmp_path / "helper.json"
    path.write_text(json.dumps(CONFIG, ensure_ascii=False))

    call_command("import_sheet_maps", a.tenant.slug, str(path))
    out = capsys.readouterr().out
    assert "옮김: customers, quotes" in out and "모형에 없는 칸: customers.memo" in out
    with with_tenant(a.tenant):
        bindings, columns = _state()
        assert bindings == [
            ("customers", "거래처", "A", 2, 1),
            ("quotes", "견적장부", "A", 1, 1),
        ]
        assert [c[:4] for c in columns] == [
            ("customers", "B", "name", "migrated"),
            ("customers", "C", "village", "migrated"),
            ("quotes", "B", "f1", "migrated"),  # 공용 모형 밖(DB 업무)은 칸을 그대로
        ]
        assert all(c[4] is not None for c in columns)  # 확인됨
        assert mapping.version() == 1
        # 관리자가 고친 맞춤
        SheetBinding.objects.filter(kind="customers").update(tab="거래처목록", version=2)
        ColumnMap.objects.filter(kind="customers", column="C").delete()
        fixed = _state()

    call_command("import_sheet_maps", a.tenant.slug, str(path))
    assert "그대로 둠: customers, quotes" in capsys.readouterr().out
    with with_tenant(a.tenant):
        assert _state() == fixed
    with with_tenant(b.tenant):
        assert not SheetBinding.objects.exists()


def test_later_import_raises_the_version(two_tenants: tuple[Seat, Seat], tmp_path: Path) -> None:
    """뒤에 더한 종류는 판이 올라 도우미가 새 판인 줄 안다."""
    a, _ = two_tenants
    path = tmp_path / "helper.json"
    with with_tenant(a.tenant):
        _binding(3)
    path.write_text(json.dumps(CONFIG, ensure_ascii=False))
    call_command("import_sheet_maps", a.tenant.slug, str(path))
    with with_tenant(a.tenant):
        assert mapping.version() == 4
        assert SheetBinding.objects.get(kind="quotes").version == 4


@pytest.mark.parametrize(
    "sheets",
    [
        None,  # sheets 없음
        {"customers": {"tab": "거래처"}},  # id_col·columns 없음
        {"customers": {"tab": "거래처", "id_col": "A", "columns": {"name": "B", "phone": "b"}}},
        {"customers": {"tab": "거래처", "id_col": "1", "columns": {}}},
    ],
)
def test_import_command_rejects_a_bad_config_and_writes_nothing(
    two_tenants: tuple[Seat, Seat], tmp_path: Path, sheets: object
) -> None:
    a, _ = two_tenants
    path = tmp_path / "helper.json"
    path.write_text(json.dumps({"sheets": sheets}, ensure_ascii=False))
    with pytest.raises(CommandError):
        call_command("import_sheet_maps", a.tenant.slug, str(path))
    with with_tenant(a.tenant):
        assert not SheetBinding.objects.exists()


# ── 마이그레이션 ──

_NEW = {"connector_sheetbinding", "connector_columnmap", "connector_sheetheader"}


def _tables() -> set[str]:
    return set(connection.introspection.table_names())


def _sheet_width() -> int:
    with connection.cursor() as c:
        columns = connection.introspection.get_table_description(c, "connector_snapshot")
    return next(int(col.display_size or 0) for col in columns if col.name == "sheet")


@pytest.fixture
def executor(transactional_db: None) -> Generator[MigrationExecutor]:
    run = MigrationExecutor(connection)
    yield run
    run.loader.build_graph()
    run.migrate(run.loader.graph.leaf_nodes())  # 마지막 판까지(뒤 시험의 표)


def test_mapping_migration_rolls_back_and_forward(executor: MigrationExecutor) -> None:
    executor.migrate([("connector", "0005_reply_outlet")])
    assert not _NEW & _tables()
    assert _sheet_width() == 16
    executor.loader.build_graph()
    executor.migrate([("connector", "0006_sheet_mapping")])
    assert _tables() >= _NEW
    assert _sheet_width() == 32
