"""도우미 한 바퀴: 일감 끌어오기 → 처리 → 결과 보고, 그리고 사본 보내기(해시가 같으면 본문 생략).

쓰기 일감: 엑셀이 쓸 수 있는지 보고 → 서버에 쓰기 직전 확인 → id 칸으로 줄을 찾아 있으면 고치고
없으면 아래에 더함(일감의 칸만) → 저장 → 다시 읽어 대조. 저장까지 되고 대조가 맞아야 완료다.
`update_only` 일감(단가)이나 `update_only` 줄(사본과 다른 칸만 실은 변경·취소)은 줄이 없으면
아무것도 쓰지 않고 불일치(`missing`)로 보고한다.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import threading
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from axhelper.excel import Busy, ExcelPort, ReadOnly, Row, SaveFailed, SheetMap
from axhelper.server import Poster, ServerError

POLL_SECONDS = 5
_B32 = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"


def new_id() -> str:
    """ULID 꼴 줄 id(시각 48비트 + 난수 80비트) — 서버가 만드는 줄 id 와 같은 모양."""
    n = (time.time_ns() // 1_000_000) << 80 | int.from_bytes(os.urandom(10))
    return "".join(_B32[(n >> (5 * i)) & 31] for i in reversed(range(26)))


def norm(value: Any) -> str:
    """엑셀에서 다시 읽은 값과 일감의 값을 견주는 꼴(숫자 3.0 == "3", 날짜는 ISO)."""
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    text = str(value).strip()
    try:
        number = Decimal(text)
    except InvalidOperation:
        return text
    return format(number.normalize(), "f") if number.is_finite() else text


def digest(rows: list[Row]) -> str:
    canon = json.dumps(
        [[r.row, r.id, r.values] for r in rows], ensure_ascii=False, sort_keys=True, default=str
    )
    return hashlib.sha256(canon.encode()).hexdigest()


@dataclass
class Helper:
    server: Poster
    excel: ExcelPort
    sheets: dict[str, SheetMap]  # 서버 시트 이름(customers·products·orders) → 읽고 쓰는 법
    sent: dict[str, str] = field(default_factory=dict)  # 시트 → 마지막으로 보낸 해시
    seen: dict[tuple[str, int], Any] = field(default_factory=dict)  # 지난 바퀴의 손 줄 값

    # ── 사본 ──

    def _fill_ids(self, sheet: SheetMap, rows: list[Row]) -> list[Row]:
        """id 칸이 빈 줄에 id 를 채운다. 맨 아랫줄과 지난 바퀴 뒤 바뀐 줄은 입력 중일 수 있어
        건너뛴다. 저장하지 못하면 채운 id 를 사본에 싣지 않는다."""
        before, self.seen = self.seen, {(sheet.tab, r.row): r.values for r in rows if not r.id}
        blanks = [r for r in rows[:-1] if not r.id and before.get((sheet.tab, r.row)) == r.values]
        if not blanks:
            return rows
        try:
            self.excel.ready()
            for r in blanks:
                self.excel.put(sheet, r.row, {sheet.id_col: new_id()})
            self.excel.save()
            return self.excel.read(sheet)
        except Busy, ReadOnly, SaveFailed:
            unsaved = {r.row for r in blanks}
            return [
                Row(r.row, "" if r.row in unsaved else r.id, r.values)
                for r in self.excel.read(sheet)
            ]

    def _snapshots(self) -> dict[str, Any]:
        out = {}
        for name, sheet in self.sheets.items():
            rows = self.excel.read(sheet)
            if sheet.fill_ids:
                rows = self._fill_ids(sheet, rows)
            h = digest(rows)
            body: dict[str, Any] = {"digest": h}
            if self.sent.get(name) != h:
                body["rows"] = [{"row": r.row, "id": r.id, "values": r.values} for r in rows]
            out[name] = self.server.post(f"snapshot/{name}", body, compress=True)
            self.sent[name] = h
        return out

    def send_snapshots(self) -> dict[str, Any]:
        with self.excel:
            return self._snapshots()

    # ── 쓰기 ──

    def _write(self, job: dict[str, Any]) -> tuple[str, dict[str, Any]] | None:
        payload = job["payload"]
        sheet = self.sheets[payload["sheet"]]
        try:
            self.excel.ready()
        except (Busy, ReadOnly) as e:
            return "wait", {"wait": type(e).__name__}
        try:
            self.server.post(f"jobs/{job['id']}/begin", {"attempt": job["attempt"]})
        except ServerError as e:
            if e.status == 409:  # 닫혔거나(직접 넣음) 기한이 지났다 — 쓰지 않는다
                return None
            raise
        read = [r for r in self.excel.read(sheet) if r.id]
        counts = Counter(r.id for r in read)
        twice = [x["id"] for x in payload["lines"] if counts[x["id"]] > 1]
        if twice:  # 같은 id 두 줄 — 어느 줄인지 모르니 쓰지 않는다
            return "mismatch", {"duplicate": twice}
        found = {r.id: r.row for r in read}
        missing = [
            x["id"]
            for x in payload["lines"]
            if x["id"] not in found and (payload.get("update_only") or x.get("update_only"))
        ]
        if missing:  # 있는 줄만 고치는 일감·줄 — 덧붙이지 않는다
            return "mismatch", {"missing": missing}
        below = self.excel.last_row(sheet)
        placed: dict[str, int] = {}
        try:
            for line in payload["lines"]:
                row = found.get(line["id"])
                if row is not None and payload.get("resume"):
                    placed[line["id"]] = row  # 결과 모름 — 줄이 있으면 대조만
                    continue
                if row is None:
                    below += 1
                    row = below
                put = {
                    col: line["cells"][name]
                    for name, col in sheet.columns.items()
                    if name in line["cells"]
                }
                self.excel.put(sheet, row, {**put, sheet.id_col: line["id"]})
                placed[line["id"]] = row
            self.excel.save()
        except (Busy, ReadOnly) as e:
            return "wait", {"wait": type(e).__name__}
        except SaveFailed as e:
            return "failed", {"error": f"저장 실패: {e}"}
        again = {r.id: r for r in self.excel.read(sheet)}
        lines = {}
        for line in payload["lines"]:
            got = again.get(line["id"])
            match = got is not None and all(
                norm(got.values.get(name)) == norm(value)
                for name, value in line["cells"].items()
                if name in sheet.columns
            )
            lines[line["id"]] = {"row": placed.get(line["id"]), "match": match}
        ok = all(x["match"] for x in lines.values())
        return ("done" if ok else "mismatch"), {"lines": lines}

    # ── 한 바퀴 ──

    def tick(self) -> int:
        """일감을 집어 처리하고 보고한다. 처리한 일감 수."""
        jobs = self.server.post("jobs/claim", {})["jobs"]
        if not jobs:
            return 0
        with self.excel:
            wrote = False
            for job in jobs:
                done: tuple[str, dict[str, Any]] | None
                if job["kind"] == "read":
                    self.sent.clear()  # 「지금 읽기」는 본문을 다시 보낸다
                    got = self._snapshots()
                    done = "done", {"sheets": {k: v["read_at"] for k, v in got.items()}}
                elif job["kind"] == "write":
                    done = self._write(job)
                    wrote = wrote or (done is not None and done[0] != "wait")
                else:  # 이 판이 모르는 일감 — 실패로 돌려 사람이 보게
                    done = "failed", {"error": f"모르는 일감 {job['kind']}"}
                if done is not None:
                    self._report(job, *done)
            if wrote:
                self._snapshots()  # 쓰기 직후 사본
        return len(jobs)

    def _report(self, job: dict[str, Any], outcome: str, result: dict[str, Any]) -> None:
        body = {"attempt": job["attempt"], "outcome": outcome, "result": result}
        try:
            self.server.post(f"jobs/{job['id']}/result", body)
        except ServerError as e:
            if e.status != 409:  # 409: 기한이 지나 남이 집었다 — 버린다
                raise

    def run(self, stop: threading.Event) -> None:  # pragma: no cover — 운영 루프
        while not stop.is_set():
            with contextlib.suppress(ServerError, OSError):  # 다음 바퀴에 다시
                self.tick()
                self.send_snapshots()  # 바뀌었으면 본문, 아니면 해시만
            stop.wait(POLL_SECONDS)
