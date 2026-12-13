from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

from config import test_db_template as template


def _repository(root: Path) -> Path:
    for name in ("uv.lock", "config/settings.py", "config/settings_test.py"):
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(name)
    (root / "app/migrations").mkdir(parents=True)
    (root / "app/migrations/0001_initial.py").write_text("one")
    return root


def test_a_new_migration_changes_the_name(tmp_path: Path) -> None:
    root = _repository(tmp_path)
    before = template.template_name(root)

    (root / "app/migrations/0002_more.py").write_text("two")

    assert template.template_name(root) != before


def test_pycache_does_not_change_the_name(tmp_path: Path) -> None:
    root = _repository(tmp_path)
    before = template.template_name(root)

    (root / "app/migrations/__pycache__").mkdir()
    (root / "app/migrations/__pycache__/0001_initial.cpython.pyc").write_bytes(b"compiled")

    assert template.template_name(root) == before


@pytest.mark.parametrize("built_before_the_change", [True, False])
def test_without_a_template_of_the_current_hash_none_is_chosen(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, built_before_the_change: bool
) -> None:
    root = _repository(tmp_path)
    built = {template.template_name(root): ""} if built_before_the_change else {}
    (root / "app/migrations/0002_more.py").write_text("two")

    @contextmanager
    def no_server(database: object) -> Iterator[None]:
        yield None

    monkeypatch.setattr(template, "_connect", no_server)
    monkeypatch.setattr(template, "_databases", lambda connection: built)

    assert template.existing_template({}, root) is None
