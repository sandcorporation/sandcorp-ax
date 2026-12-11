"""도우미 한 바퀴: 일감 끌어오기 → 처리 → 결과 보고, 그리고 사본 보내기(해시가 같으면 본문 생략).

장부 맞춤: 켤 때, 그리고 `jobs/claim` 응답의 판이 가진 판과 다를 때 `map` 을 받는다. 받은 맞춤이
설정 파일 값을 종류별로 덮고, 맞춤에 없는 종류는 설정 파일 값을 쓴다. `fill_ids` 는 맞춤에 없어
설정 파일 값, 설정에 없는 종류면 주문장부(`orders`)만 켠다. 사본은 최신 맞춤으로 읽고, 쓰기
일감은 일감에 실린 맞춤(`map`, 없으면 설정 파일 값)으로 쓴다. 사본은 시트마다 따로 보내며,
서버가 거절한 시트는 까닭을 `rejected` 와 로그에 남긴다. 내용 때문에 거절된 본문(`REFUSED`)은
엑셀 내용이나 맞춤 판이 바뀌거나 「지금 읽기」를 받기 전까지 그 시트를 보내지 않고, 그 밖의
실패는 다음 바퀴에 다시 보낸다.

머리 줄 일감(`header`): 모든 탭(또는 일감이 짚은 탭 하나)의 머리 줄을 결과로 보낸다. 줄 번호는
일감의 것, 없으면 맞춤의 것, 그것도 없으면 `pick_header_row`. 탭 이름·줄 번호·머리 값만 보낸다.

쓰기 일감: 엑셀이 쓸 수 있는지 보고 → 서버에 쓰기 직전 확인 → id 칸으로 줄을 찾아 있으면 고치고
없으면 아래에 더함(일감의 칸만) → 저장 → 다시 읽어 대조. 저장까지 되고 대조가 맞아야 완료다.
`update_only` 일감(단가)이나 `update_only` 줄(사본과 다른 칸만 실은 변경·취소)은 줄이 없으면
아무것도 쓰지 않고 불일치(`missing`)로 보고한다. `new_only` 줄(새 거래처)은 거꾸로 같은 id 줄이
있으면 아무것도 쓰지 않고 불일치(`exists`)로 보고한다(결과를 모른 채 다시 집은 일감은 대조만).
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import threading
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from axhelper.excel import (
    MAX_TABS,
    Busy,
    ExcelPort,
    ReadOnly,
    Row,
    SaveFailed,
    SheetMap,
    pick_header_row,
)
from axhelper.server import Poster, ServerError

log = logging.getLogger("axhelper")

POLL_SECONDS = 5
REFUSED = (400, 413, 422)  # 같은 본문을 다시 보내도 같은 답이 오는 상태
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
    sheets: dict[str, SheetMap]  # 설정 파일 값: 시트 이름(customers·products·orders) → 읽고 쓰는 법
    sent: dict[str, str] = field(default_factory=dict)  # 시트 → 마지막으로 보낸 해시
    refused: dict[str, str] = field(default_factory=dict)  # 시트 → 본문째 거절된 해시
    seen: dict[tuple[str, int], Any] = field(default_factory=dict)  # 지난 바퀴의 손 줄 값
    mapped: dict[str, SheetMap] = field(default_factory=dict)  # 서버에서 받은 맞춤
    map_version: int | None = None  # 받은 맞춤의 판(None 은 아직 안 받음)
    rejected: dict[str, str] = field(default_factory=dict)  # 서버가 사본을 거절한 시트 → 까닭

    # ── 맞춤 ──

    def _sheet_map(self, name: str, spec: dict[str, Any]) -> SheetMap:
        own = self.sheets.get(name)
        fill_ids = own.fill_ids if own else name == "orders"
        return SheetMap(**spec, fill_ids=fill_ids)

    def load_map(self) -> None:
        got = self.server.get("map")
        self.mapped = {n: self._sheet_map(n, spec) for n, spec in got["sheets"].items()}
        if got["version"] != self.map_version:
            self._forget_sent()  # 판이 바뀌면 모든 시트의 본문을 다시 보낸다
            self.rejected.clear()
        self.map_version = got["version"]

    # ── 사본 ──

    def _forget_sent(self) -> None:
        self.sent.clear()
        self.refused.clear()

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
        for name, sheet in {**self.sheets, **self.mapped}.items():
            rows = self.excel.read(sheet)
            if sheet.fill_ids:
                rows = self._fill_ids(sheet, rows)
            h = digest(rows)
            if self.refused.get(name) == h:
                continue
            body: dict[str, Any] = {"digest": h}
            if self.sent.get(name) != h:
                body["rows"] = [{"row": r.row, "id": r.id, "values": r.values} for r in rows]
            try:
                out[name] = self.server.post(f"snapshot/{name}", body, compress=True)
            except ServerError as e:
                if e.status in (401, 403):  # 자격 문제 — 어느 시트도 못 보낸다
                    raise
                self.sent.pop(name, None)  # 다음에 보낼 때는 본문부터
                if "rows" in body and e.status in REFUSED:
                    self.refused[name] = h
                if self.rejected.get(name) != e.reason:  # 같은 까닭은 한 번만 적는다
                    log.warning("시트 %s 사본이 거절됐다 — %s", name, e.reason)
                self.rejected[name] = e.reason
                continue
            self.sent[name] = h
            self.refused.pop(name, None)
            self.rejected.pop(name, None)
        return out

    def send_snapshots(self) -> dict[str, Any]:
        if self.map_version is None:
            self.load_map()
        with self.excel:
            return self._snapshots()

    # ── 머리 줄 ──

    def _headers(self, payload: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        tabs = self.excel.tabs()
        if (only := payload.get("tab")) is not None:
            if only not in tabs:
                return "failed", {"error": f"장부에 없는 탭: {only}"}
            tabs = [only]
        mapped = {s.tab: s.header_row for s in self.mapped.values()}
        out = []
        for tab in tabs[:MAX_TABS]:
            row = payload.get("header_row") or mapped.get(tab) or pick_header_row(self.excel, tab)
            out.append({"tab": tab, "header_row": row, "values": self.excel.header(tab, row)})
        return "done", {"headers": out}

    # ── 쓰기 ──

    def _write(self, job: dict[str, Any]) -> tuple[str, dict[str, Any]] | None:
        payload = job["payload"]
        name = payload["sheet"]
        if spec := payload.get("map"):
            sheet = self._sheet_map(name, spec)
        elif own := self.sheets.get(name) or self.mapped.get(name):
            sheet = own
        else:
            return "failed", {"error": f"맞춤이 없는 시트: {name}"}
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
        exists = [x["id"] for x in payload["lines"] if x.get("new_only") and x["id"] in found]
        if exists and not payload.get("resume"):  # 새 줄만 더하는 줄 — 있는 줄은 덮지 않는다
            return "mismatch", {"exists": exists}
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
                changes = payload.get("update_only") or line.get("update_only")
                if row is not None and payload.get("resume") and not changes:
                    # 결과 모름 — 새로 더하던 줄이 있으면 우리가 쓴 것이니 대조만(변경 줄은 다시 덮는다)
                    placed[line["id"]] = row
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
            log.warning("엑셀 저장 실패: %s", e)  # 운영체제 원문은 로그에만 — 화면에는 사람 말
            return "failed", {
                "error": "엑셀 파일을 저장하지 못했습니다. 다른 곳에서 열려 있거나 "
                "쓸 수 없는 위치는 아닌지 확인하세요."
            }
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
        claimed = self.server.post("jobs/claim", {})
        jobs = claimed["jobs"]
        if claimed["map_version"] != self.map_version:
            self.load_map()
        if not jobs:
            return 0
        with self.excel:
            wrote = False
            for job in jobs:
                done: tuple[str, dict[str, Any]] | None
                if job["kind"] == "read":
                    self._forget_sent()  # 「지금 읽기」는 본문을 다시 보낸다
                    done = self._read()
                elif job["kind"] == "header":
                    done = self._headers(job["payload"])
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

    def _read(self) -> tuple[str, dict[str, Any]]:
        got = self._snapshots()
        result: dict[str, Any] = {"sheets": {k: v["read_at"] for k, v in got.items()}}
        if not self.rejected:
            return "done", result
        result["rejected"] = dict(self.rejected)
        if got:
            return "done", result
        return "failed", result | {"error": "모든 시트의 사본이 거절됐습니다."}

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
