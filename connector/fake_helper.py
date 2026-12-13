"""검토 환경용 가짜 도우미: 진짜 도우미 본체(`axhelper`)를 서버 안에서 돌린다.

엑셀은 Excel 대신 xlsx 파일에 바로 쓰고(openpyxl), 서버와는 HTTP 대신 끝점 몸통을 바로 부른다.
운영 설정(`AX_FAKE_HELPER` 꺼짐)에서는 켜지지 않는다.
"""

from __future__ import annotations

import json
import os
import re
from typing import Any

from django.conf import settings
from openpyxl import load_workbook
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import Conflict, InvalidArgs, NotFound
from sandcorp_kit.core.models import Tenant

from axhelper.excel import (
    MAX_COLUMNS,
    Busy,
    ReadOnly,
    Row,
    SaveFailed,
    SheetMap,
    col_index,
    header_values,
    rows_of,
)
from axhelper.server import ServerError
from connector import api
from connector.models import Helper as CHelper


class Disabled(Exception):
    pass


def enabled() -> bool:
    return bool(getattr(settings, "AX_FAKE_HELPER", False))


BUSY_SUFFIX = ".busy"


class XlsxFile:
    """xlsx 파일 하나. 들어갈 때 읽고, `save` 때 파일에 쓴다."""

    def __init__(self, path: str) -> None:
        self.path = path
        self._book: Any = None

    def __enter__(self) -> XlsxFile:
        self._book = load_workbook(self.path)
        return self

    def __exit__(self, *exc: object) -> None:
        self._book = None

    def read(self, sheet: SheetMap) -> list[Row]:
        ws = self._book[sheet.tab]
        cols = {*sheet.columns.values(), sheet.id_col}
        lines = {
            n: {c: ws.cell(n, col_index(c)).value for c in cols} for n in range(1, ws.max_row + 1)
        }
        return rows_of(sheet, lines)

    def tabs(self) -> list[str]:
        return list(self._book.sheetnames)

    def header(self, tab: str, row: int) -> list[str]:
        ws = self._book[tab]
        last = min(int(ws.max_column), MAX_COLUMNS)
        # `ws.cell` 은 없는 줄을 만들어 `max_row` 를 늘린다 — 있는 줄만 읽는다
        if row > ws.max_row:
            return []
        return header_values([ws.cell(row, n).value for n in range(1, last + 1)])

    def ready(self) -> None:
        if os.path.exists(self.path + BUSY_SUFFIX):  # 검토용: 이 파일을 두면 「엑셀 사용 중」
            raise Busy
        if not os.access(self.path, os.W_OK):
            raise ReadOnly

    def put(self, sheet: SheetMap, row: int, cells: dict[str, Any]) -> None:
        ws = self._book[sheet.tab]
        for c, v in cells.items():
            cell = ws.cell(row, col_index(c))
            cell.value = v
            if isinstance(v, str):
                cell.data_type = "s"  # `=` 로 시작해도 수식이 아니라 글

    def last_row(self, sheet: SheetMap) -> int:
        return max(int(self._book[sheet.tab].max_row), sheet.header_row)

    def save(self) -> None:
        self.ready()
        try:
            self._book.save(self.path)
        except OSError as e:
            raise SaveFailed(str(e)) from e


_JOB = re.compile(r"^jobs/(?P<id>[^/]+)/(?P<what>begin|result)$")
_SNAPSHOT = re.compile(r"^snapshot/(?P<sheet>[a-z]+)$")


class LocalServer:
    """도우미 끝점 몸통을 테넌트 문맥에서 바로 부른다. 오류는 HTTP 상태로 바꿔 돌려준다."""

    def __init__(self, tenant: Tenant) -> None:
        if not enabled():
            raise Disabled("가짜 도우미는 검토 환경에서만 켠다(FAKE_HELPER)")
        self.tenant = tenant

    def _seen(self) -> None:
        """부를 때마다 「마지막으로 온 때」를 남긴다 — 없으면 「도우미 꺼짐」 띠가 뜬다."""
        CHelper.objects.update_or_create(
            defaults={"client_id": "fake", "version": "fake", "seen_at": now()}
        )

    def _call(self, path: str, data: dict[str, Any]) -> dict[str, Any]:
        if path == "jobs/claim":
            return api.do_claim(data)
        if m := _JOB.match(path):
            run = api.do_begin if m["what"] == "begin" else api.do_result
            return run(m["id"], data)
        if m := _SNAPSHOT.match(path):
            return api.do_snapshot(m["sheet"], data)
        raise NotFound(path)

    def get(self, path: str) -> Any:
        if path != "map":
            raise ServerError(404, path.encode())
        with with_tenant(self.tenant):
            return json.loads(json.dumps(api.do_map()))

    def post(self, path: str, data: dict[str, Any], *, compress: bool = False) -> Any:
        body = json.loads(json.dumps(data, ensure_ascii=False, default=str))
        try:
            with with_tenant(self.tenant):
                self._seen()
                got = self._call(path, body)
        except NotFound as e:
            raise ServerError(404, str(e).encode()) from e
        except Conflict as e:
            raise ServerError(409, str(e).encode()) from e
        except InvalidArgs as e:
            raise ServerError(400, str(e).encode()) from e
        return json.loads(json.dumps(got, default=str))
