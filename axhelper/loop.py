"""도우미 한 바퀴: 일감 끌어오기 → 처리 → 결과 보고, 그리고 사본 보내기(해시가 같으면 본문 생략)."""

from __future__ import annotations

import contextlib
import hashlib
import json
import threading
from dataclasses import dataclass, field
from typing import Any

from axhelper.excel import ExcelPort, Row, SheetMap
from axhelper.server import Server, ServerError

POLL_SECONDS = 5


def digest(rows: list[Row]) -> str:
    canon = json.dumps(
        [[r.row, r.id, r.values] for r in rows], ensure_ascii=False, sort_keys=True, default=str
    )
    return hashlib.sha256(canon.encode()).hexdigest()


@dataclass
class Helper:
    server: Server
    excel: ExcelPort
    sheets: dict[str, SheetMap]  # 서버 시트 이름(customers·products·orders) → 읽는 법
    sent: dict[str, str] = field(default_factory=dict)  # 시트 → 마지막으로 보낸 해시

    def send_snapshots(self) -> dict[str, Any]:
        out = {}
        for name, sheet in self.sheets.items():
            rows = self.excel.read(sheet)
            h = digest(rows)
            body: dict[str, Any] = {"digest": h}
            if self.sent.get(name) != h:
                body["rows"] = [{"row": r.row, "id": r.id, "values": r.values} for r in rows]
            out[name] = self.server.post(f"snapshot/{name}", body, compress=True)
            self.sent[name] = h
        return out

    def tick(self) -> int:
        """일감을 집어 처리하고 보고한다. 처리한 일감 수."""
        jobs = self.server.post("jobs/claim", {})["jobs"]
        for job in jobs:
            result: dict[str, Any]
            if job["kind"] == "read":
                self.sent.clear()  # 「지금 읽기」는 본문을 다시 보낸다
                got = self.send_snapshots()
                result = {"sheets": {k: v["read_at"] for k, v in got.items()}}
                ok = True
            else:  # 이 판이 모르는 일감 — 실패로 돌려 사람이 보게
                result, ok = {"error": f"모르는 일감 {job['kind']}"}, False
            try:
                self.server.post(
                    f"jobs/{job['id']}/result",
                    {"attempt": job["attempt"], "ok": ok, "result": result},
                )
            except ServerError as e:
                if e.status != 409:  # 409: 기한이 지나 남이 집었다 — 버린다
                    raise
        return len(jobs)

    def run(self, stop: threading.Event) -> None:  # pragma: no cover — 운영 루프
        while not stop.is_set():
            with contextlib.suppress(ServerError, OSError):  # 다음 바퀴에 다시
                self.tick()
            stop.wait(POLL_SECONDS)
