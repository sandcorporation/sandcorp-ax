"""`python -m axhelper <설정.json>` — 직원 로그인 세션에서 돈다(시작 프로그램에 등록).

설정 파일(JSON): server, token_url, client_id, secret_file(DPAPI 로 감싼 비밀), workbook,
sheets({customers|products|orders: {tab, id_col, columns, header_row, fill_ids}}).
`sheets` 는 서버에 장부 맞춤이 없는 종류에만 쓰인다(`fill_ids` 는 늘 여기 값).
"""

from __future__ import annotations

import json
import logging
import sys
import threading
from pathlib import Path

from axhelper.excel import ComExcel, SheetMap
from axhelper.loop import Helper
from axhelper.server import Server
from axhelper.transport import urllib_transport


def unprotect(path: Path) -> str:  # pragma: no cover — Windows DPAPI(사용자 범위)
    import win32crypt  # type: ignore[import-untyped]

    _, secret = win32crypt.CryptUnprotectData(path.read_bytes(), None, None, None, 0)
    return bytes(secret).decode()


def main(argv: list[str]) -> None:  # pragma: no cover — 운영 진입점
    logging.basicConfig(format="%(asctime)s %(levelname)s %(message)s")
    conf = json.loads(Path(argv[1]).read_text(encoding="utf-8"))
    server = Server(
        base=conf["server"],
        token_url=conf["token_url"],
        client_id=conf["client_id"],
        secret=unprotect(Path(conf["secret_file"])),
        transport=urllib_transport,
    )
    sheets = {name: SheetMap(**spec) for name, spec in conf["sheets"].items()}
    Helper(server, ComExcel(conf["workbook"]), sheets).run(threading.Event())


if __name__ == "__main__":  # pragma: no cover
    main(sys.argv)
