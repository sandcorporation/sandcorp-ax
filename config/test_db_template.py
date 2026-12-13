"""로컬 시험 DB 템플릿: 마이그레이션 적용본을 한 번 만들고 pytest 가 복제한다.

`make db` 가 `python -m config.test_db_template` 로 만든다. 이름에 입력(CI 캐시 키와 같은 파일)의
해시가 들어가, 마이그레이션이 바뀌면 옛 템플릿은 골라지지 않는다. 임시 이름에 migrate 를 끝낸 뒤
해시 이름으로 바꾸므로 만들다 끊긴 것은 쓰이지 않는다.
"""

import contextlib
import hashlib
import os
import re
import secrets
import subprocess
import sys
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import psycopg
from psycopg import sql

ROOT = Path(__file__).resolve().parent.parent
PREFIX = "axtpl_"
KEEP = 3  # 마이그레이션이 다른 워크트리들이 번갈아 쓴다
STALE_SECONDS = 3600  # 이보다 묵은 임시 DB 는 끊긴 것
_OURS = re.compile(rf"{PREFIX}[0-9a-f]{{16}}")
_TEMPORARY = re.compile(rf"{PREFIX}[0-9a-f]{{16}}_tmp(\d+)_[0-9a-f]{{8}}")


def template_name(root: Path = ROOT) -> str:
    files = [root / "uv.lock", root / "config/settings.py", root / "config/settings_test.py"]
    files += root.glob("*/migrations/**/*")
    digest = hashlib.sha256()
    for path in sorted(files):
        if path.is_file() and "__pycache__" not in path.parts:
            content = path.read_bytes()
            digest.update(f"{path.relative_to(root).as_posix()}\0{len(content)}\0".encode())
            digest.update(content)
    return PREFIX + digest.hexdigest()[:16]


def _connect(database: Mapping[str, Any]) -> psycopg.Connection:
    return psycopg.connect(
        host=database["HOST"],
        port=database["PORT"],
        user=database["USER"],
        password=database["PASSWORD"],
        dbname="postgres",
        autocommit=True,
    )


def _databases(connection: psycopg.Connection) -> dict[str, str]:
    """이름 → 주석(마지막으로 쓴 시각)."""
    rows = connection.execute(
        "select datname, coalesce(shobj_description(oid, 'pg_database'), '') from pg_database"
    )
    return {str(name): str(comment) for name, comment in rows}


def existing_template(database: Mapping[str, Any], root: Path = ROOT) -> str | None:
    """지금 입력의 템플릿이 있으면 그 이름. 없으면 시험 DB 는 처음부터 마이그레이션한다."""
    name = template_name(root)
    with _connect(database) as connection:
        return name if name in _databases(connection) else None


def _drop(connection: psycopg.Connection, name: str) -> None:
    with contextlib.suppress(psycopg.errors.ObjectInUse):  # 다른 곳이 쓰는 중 — 다음에 지운다
        connection.execute(sql.SQL("drop database if exists {}").format(sql.Identifier(name)))


def _migrate(name: str) -> None:
    subprocess.run(
        [sys.executable, "manage.py", "migrate", "--noinput", "--settings=config.settings_test"],
        cwd=ROOT,
        env={**os.environ, "DB_NAME": name},
        check=True,
        stdout=subprocess.DEVNULL,
    )


def build(database: Mapping[str, Any]) -> str:
    name = template_name()
    with _connect(database) as connection:
        if name not in _databases(connection):
            temporary = f"{name}_tmp{int(time.time())}_{secrets.token_hex(4)}"  # noqa: TID251
            connection.execute(sql.SQL("create database {}").format(sql.Identifier(temporary)))
            try:
                _migrate(temporary)
                connection.execute(
                    sql.SQL("alter database {} rename to {}").format(
                        sql.Identifier(temporary), sql.Identifier(name)
                    )
                )
            except psycopg.errors.DuplicateDatabase:
                pass  # 다른 곳이 먼저 만들었다
            finally:
                _drop(connection, temporary)  # 이름을 바꿨으면 아무것도 없다
        _mark_used(connection, name)
        _prune(connection, name)
    return name


def _mark_used(connection: psycopg.Connection, name: str) -> None:
    now = sql.Literal(str(time.time()))  # noqa: TID251
    connection.execute(sql.SQL("comment on database {} is {}").format(sql.Identifier(name), now))


def _prune(connection: psycopg.Connection, current: str) -> None:
    """이 장치가 만든 이름만: 최근에 쓴 `KEEP` 개를 남기고, 끊긴 임시 DB 를 지운다."""
    databases = _databases(connection)
    others = sorted(
        (n for n in databases if _OURS.fullmatch(n) and n != current),
        key=lambda n: float(databases[n] or 0),
        reverse=True,
    )
    for name in others[KEEP - 1 :]:
        _drop(connection, name)
    for name in databases:
        made = _TEMPORARY.fullmatch(name)
        if made and time.time() - int(made[1]) > STALE_SECONDS:  # noqa: TID251
            _drop(connection, name)


if __name__ == "__main__":
    from config.settings_test import DATABASES

    print(f"시험 DB 템플릿: {build(DATABASES['default'])}")
