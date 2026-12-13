"""엑셀 쓰기: 확인 → 줄 쓰기 → 저장 → 대조 → 완료, 직접 넣음 경합, 대기·실패, 빈 id 채우기.

도우미 본체(`axhelper`)를 가짜 엑셀 포트로 돌리고 서버 끝점 몸통에 바로 붙인다(`LocalServer`).
"""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from django.core.management import CommandError, call_command
from django.test import override_settings
from openpyxl import Workbook, load_workbook
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant

from accounts.testing import Seat
from axhelper.excel import Busy, FakeExcel, SheetMap
from axhelper.loop import Helper
from connector import jobs, snapshots
from connector.fake_helper import Disabled, LocalServer, XlsxFile
from connector.models import Helper as HelperRow
from connector.models import Job, SnapshotRow, Write
from connector.testing import bind, job_of
from intake import flows
from intake.models import LedgerEntry, Message
from orders import reference
from orders.models import OrderLine

pytestmark = pytest.mark.usefixtures("recorded_drafts")

DATA = Path(__file__).parents[2] / "orders" / "tests" / "data" / "reference.json"
T0 = datetime(2026, 4, 14, 0, 0, tzinfo=UTC)


def _writes(seat: Seat, query: str = "") -> str:
    """쓰기 상태 화면 — 닫힌 쓰기는 그날 것만 보이니 T0 날에 본다."""
    with use_clock(FixedClock(T0 + timedelta(hours=1))):
        return seat.client.get(seat.url(f"writes/{query}")).content.decode()


CLOSE = "엑셀에 직접 넣음으로 닫기"
ORDER = (
    "--------------- 2026년 4월 14일 화요일 ---------------\n"
    "[박말순] [오전 7:02] 복합비료 세포 진딧컷 두병"
)
ORDERS = SheetMap(
    tab="주문장부",
    id_col="A",
    columns={"customer_name": "B", "code": "C", "qty": "D", "unit": "E", "driver": "F"},
    fill_ids=True,
)


def _book() -> FakeExcel:
    return FakeExcel(
        {
            "주문장부": {
                1: {"A": "id", "B": "거래처", "C": "품목", "D": "수량", "E": "단위", "F": "기사"},
                2: {"B": "손으로 쓴 줄", "C": "F04", "D": 1, "E": "포"},
                3: {"B": "입력 중", "C": "F0"},  # 맨 아랫줄 — 직원이 쓰는 중일 수 있다
            }
        }
    )


def _confirmed(seat: Seat) -> Message:
    with with_tenant(seat.tenant):
        reference.replace(json.loads(DATA.read_text()))
    with use_clock(FixedClock(T0)):
        assert seat.client.post(seat.url(), {"text": ORDER}).status_code == 303
    with with_tenant(seat.tenant):
        m = Message.objects.get()
    d = m.draft
    form: dict[str, Any] = {
        "kind": d["kind"],
        "customer": d["customer"]["code"],
        "lines": str(len(d["lines"])),
        "delivery_date": d["delivery_date"],
        "note": d["note"],
    }
    with with_tenant(seat.tenant):
        form["draft-version"] = flows.version(m)
    for i, line in enumerate(d["lines"]):
        form |= {f"code-{i}": line["code"], f"qty-{i}": str(line["qty"]), f"unit-{i}": line["unit"]}
    with use_clock(FixedClock(T0 + timedelta(seconds=20))):
        assert seat.client.post(seat.url(f"m/{m.id}/"), form).status_code == 303
    return m


def _helper(seat: Seat, excel: FakeExcel) -> Helper:
    bind(seat.tenant, {"orders": ORDERS})
    return Helper(LocalServer(seat.tenant), excel, {"orders": ORDERS})


def _write(seat: Seat) -> Write:
    with with_tenant(seat.tenant):
        return Write.objects.select_related("job").get()


def _actions(seat: Seat) -> list[str]:
    with with_tenant(seat.tenant):
        return [
            a
            for a in LedgerEntry.objects.values_list("action", flat=True)
            if a.startswith("write_")
        ]


def test_confirm_writes_two_lines_saves_and_verifies(two_tenants: tuple[Seat, Seat]) -> None:
    a, b = two_tenants
    _confirmed(a)
    with with_tenant(a.tenant):
        ids = sorted(OrderLine.objects.values_list("ref", flat=True))
    assert len(ids) == 2  # 품목 둘 → 줄 둘·id 둘

    excel = _book()
    helper = _helper(a, excel)
    with use_clock(FixedClock(T0 + timedelta(minutes=1))):
        helper.send_snapshots()  # 손 줄을 처음 본다 — 아직 채우지 않는다
        helper.send_snapshots()
        hand = excel.saved["주문장부"]
        assert hand[2]["A"] and not hand[3].get("A")  # 그대로인 손 줄은 채우고 맨 아랫줄은 둔다
        assert helper.tick() == 1

    saved = excel.saved["주문장부"]
    written = {line["A"]: line for n, line in saved.items() if line.get("A") in ids}
    assert sorted(written) == ids
    assert {(x["C"], x["D"]) for x in written.values()} == {("F01", "3"), ("P02", "2")}
    assert all("F" not in x for x in written.values())  # 일감에 없는 칸(기사)은 쓰지 않는다

    write = _write(a)
    assert (write.status, job_of(write).status) == ("done", "done")
    assert set(job_of(write).result["lines"]) == set(ids)
    assert _actions(a) == ["write_done"]
    with with_tenant(a.tenant):
        assert snapshots.mismatch_count() == 0
        keys = set(SnapshotRow.objects.values_list("key", flat=True))
        assert keys == {*ids, saved[2]["A"], saved[3]["A"]}  # 이제 맨 아랫줄이 아니다

    page = _writes(a)
    assert 'ax-dot">완료<' in page and CLOSE not in page
    with with_tenant(b.tenant):
        assert not Write.objects.exists() and not Job.objects.exists()
    assert _helper(b, FakeExcel()).tick() == 0
    assert 'ax-dot">완료<' not in _writes(b)


def test_lost_report_retaken_finds_lines_by_id(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    _confirmed(a)
    excel = _book()

    class LosesReport(LocalServer):
        def post(self, path: str, data: dict[str, Any], *, compress: bool = False) -> Any:
            if path.endswith("/result"):
                raise OSError("연결 끊김")  # 썼지만 보고가 닿지 않았다
            return super().post(path, data, compress=compress)

    with use_clock(FixedClock(T0 + timedelta(minutes=1))), pytest.raises(OSError):
        Helper(LosesReport(a.tenant), excel, {"orders": ORDERS}).tick()
    assert job_of(_write(a)).status == "writing"
    rows = {n for n, line in excel.saved["주문장부"].items() if line.get("C") in ("F01", "P02")}
    first = next(iter(rows))
    excel.book["주문장부"][first]["F"] = "기사 갑"  # 그사이 직원이 기사 칸을 채웠다

    puts = excel.puts
    with use_clock(FixedClock(T0 + timedelta(minutes=4))):  # 기한 지남 → 결과 모름으로 다시 집힘
        assert _helper(a, excel).tick() == 1
    assert excel.puts == puts  # 줄이 있으니 대조만
    again = {n for n, line in excel.saved["주문장부"].items() if line.get("C") in ("F01", "P02")}
    assert again == rows and len(rows) == 2
    assert excel.saved["주문장부"][first]["F"] == "기사 갑"
    assert _write(a).status == "done"


def test_manual_close_races_with_helper(two_tenants: tuple[Seat, Seat]) -> None:
    a, b = two_tenants
    m = _confirmed(a)
    server, excel = LocalServer(a.tenant), _book()
    with use_clock(FixedClock(T0 + timedelta(minutes=1))):
        job = server.post("jobs/claim", {})["jobs"][0]  # 도우미가 집었고 쓰기 직전 확인 전
        r = b.client.post(b.url(f"m/{m.id}/"), {"action": "manual", "sure": "1"})
        assert r.status_code == 404  # 다른 테넌트는 닫지 못한다
        assert (
            a.client.post(a.url(f"m/{m.id}/"), {"action": "manual", "sure": "1"}).status_code == 303
        )
        assert _helper(a, excel)._write(job) is None  # 돌아와도 쓰지 않는다
    assert excel.puts == 0
    write = _write(a)
    assert (write.status, job_of(write).status) == ("manual", "closed")
    with with_tenant(a.tenant):
        entry = LedgerEntry.objects.get(action="write_manual")
        assert entry.actor_id == a.user.pk and entry.message_id == m.id
    page = _writes(a)
    assert 'ax-dot">닫힘<' in page and CLOSE not in page
    r = a.client.post(a.url(f"m/{m.id}/"), {"action": "resend"})  # 되돌릴 수 없다
    assert r.status_code == 409


def test_close_after_begin_waits_for_result(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    m = _confirmed(a)
    server = LocalServer(a.tenant)
    with use_clock(FixedClock(T0 + timedelta(minutes=1))):
        job = server.post("jobs/claim", {})["jobs"][0]
        server.post(f"jobs/{job['id']}/begin", {"attempt": job["attempt"]})
        r = a.client.post(a.url(f"m/{m.id}/"), {"action": "manual", "sure": "1"})
    assert r.status_code == 409 and "결과를 기다립니다" in r.content.decode()
    assert _write(a).status == "waiting"


def test_busy_waits_save_failure_is_not_done(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    m = _confirmed(a)
    excel = _book()
    helper = _helper(a, excel)
    with use_clock(FixedClock(T0 + timedelta(minutes=1))):
        helper.send_snapshots()
        excel.busy = True
        helper.tick()
        assert (excel.puts, job_of(_write(a)).status, _write(a).status) == (0, "open", "waiting")
        assert "끝나길 기다리는 중" in _writes(a)  # 대기에 까닭이 보인다
        excel.busy, excel.read_only = False, True
        helper.tick()
        assert (excel.puts, _write(a).status) == (0, "waiting")
        assert "읽기 전용" in _writes(a)
        excel.read_only, excel.save_fails = False, True
        helper.tick()
    assert _write(a).status == "failed" and _actions(a) == ["write_failed"]
    assert "저장하지 못했습니다" in _writes(a) and "Errno" not in _writes(a)
    with with_tenant(a.tenant):  # 채운 id 를 저장하지 못했으니 사본에 싣지 않는다
        assert SnapshotRow.objects.get(row=2).key == ""

    page = _writes(a)
    assert 'ax-dot">실패<' in page and 'value="resend"' in page
    with use_clock(FixedClock(T0 + timedelta(seconds=90))):
        assert a.client.post(a.url(f"m/{m.id}/"), {"action": "resend"}).status_code == 303
    excel.save_fails = False
    with use_clock(FixedClock(T0 + timedelta(minutes=2))):
        assert helper.tick() == 1
    assert _write(a).status == "done"
    assert _actions(a) == ["write_failed", "write_resent", "write_done"]


def test_busy_mid_write_then_retry_is_not_mismatch(two_tenants: tuple[Seat, Seat]) -> None:
    """새 줄을 몇 줄 넣다 바빠져 멈춘 일감이 다시 와도 이미 들어간 줄을 불일치로 보지 않는다."""
    a, _ = two_tenants
    excel = _book()
    helper = _helper(a, excel)
    with with_tenant(a.tenant):
        lines = [
            {"id": f"N{i}", "new_only": True, "cells": {"customer_name": f"새{i}", "code": "F01"}}
            for i in (1, 2)
        ]
        jobs.create(Job.Kind.WRITE, {"sheet": "orders", "lines": lines})
    put = excel.put

    def busy_after_first(sheet: SheetMap, row: int, cells: dict[str, Any]) -> None:
        put(sheet, row, cells)
        excel.busy = True  # 첫 줄을 넣자마자 바빠진다

    excel.put = busy_after_first  # type: ignore[method-assign]
    with use_clock(FixedClock(T0 + timedelta(minutes=1))):
        helper.tick()
        assert excel.puts == 1
        excel.busy = False
        excel.put = put  # type: ignore[method-assign]
        helper.tick()
    with with_tenant(a.tenant):
        job = Job.objects.get()
    assert job.status == "done" and job.result["lines"]["N1"]["match"]
    assert excel.puts == 2  # 들어간 N1 은 대조만, N2 만 새로 넣는다


def test_fake_helper_is_seen_and_can_be_busy(
    two_tenants: tuple[Seat, Seat], tmp_path: Path
) -> None:
    a, _ = two_tenants
    book = Workbook()
    book.save(tmp_path / "orders.xlsx")
    with with_tenant(a.tenant):
        assert not HelperRow.objects.exists()
    server = LocalServer(a.tenant)
    server.post("jobs/claim", {})
    with with_tenant(a.tenant):
        assert HelperRow.objects.count() == 1  # 도우미 꺼짐 띠가 뜨지 않는다
    (tmp_path / "orders.xlsx.busy").touch()
    with XlsxFile(str(tmp_path / "orders.xlsx")) as file, pytest.raises(Busy):
        file.ready()


def test_fake_helper_writes_xlsx_and_is_off_in_production(
    two_tenants: tuple[Seat, Seat], tmp_path: Path
) -> None:
    a, _ = two_tenants
    _confirmed(a)
    book = Workbook()
    ws = book.active
    assert ws is not None
    ws.title = "주문장부"
    ws.append(["id", "거래처", "품목", "수량", "단위", "기사"])
    book.save(tmp_path / "orders.xlsx")
    spec = {k: getattr(ORDERS, k) for k in ("tab", "id_col", "columns", "fill_ids")}
    conf = {"workbook": str(tmp_path / "orders.xlsx"), "sheets": {"orders": spec}}
    (tmp_path / "helper.json").write_text(json.dumps(conf, ensure_ascii=False))

    call_command("import_sheet_maps", "alpha", str(tmp_path / "helper.json"))
    with use_clock(FixedClock(T0 + timedelta(minutes=1))):
        call_command("fake_helper", "alpha", str(tmp_path / "helper.json"), "--once")
    ws = load_workbook(tmp_path / "orders.xlsx")["주문장부"]
    assert sorted(str(ws.cell(n, 3).value) for n in (2, 3)) == ["F01", "P02"]
    assert _write(a).status == "done"

    with override_settings(AX_FAKE_HELPER=False):
        with pytest.raises(Disabled):
            LocalServer(a.tenant)
        with pytest.raises(CommandError):
            call_command("fake_helper", "alpha", str(tmp_path / "helper.json"), "--once")


def test_fake_helper_writes_leading_sign_text_as_text(
    two_tenants: tuple[Seat, Seat], tmp_path: Path
) -> None:
    a, _ = two_tenants
    text = "=1+1"
    a.user.first_name = text  # 「받은 사람」
    a.user.save(update_fields=["first_name"])
    _confirmed(a)
    columns = {"by": "B", "note": "C", "source": "D", "item_raw": "E", "customer_name": "F"}
    with with_tenant(a.tenant):
        job = Job.objects.get()
        for line in job.payload["lines"]:
            assert line["cells"]["by"] == text
            line["cells"] |= dict.fromkeys(columns, text)
        job.save(update_fields=["payload"])
        first = job.payload["lines"][0]["id"]
    book = Workbook()
    ws = book.active
    assert ws is not None
    ws.title = "주문장부"
    ws.append(["id", "받은 사람", "비고", "원문", "품목 원문", "거래처"])
    book.save(tmp_path / "orders.xlsx")
    spec = {"tab": "주문장부", "id_col": "A", "columns": columns, "fill_ids": True}
    conf = {"workbook": str(tmp_path / "orders.xlsx"), "sheets": {"orders": spec}}
    (tmp_path / "helper.json").write_text(json.dumps(conf, ensure_ascii=False))
    call_command("import_sheet_maps", "alpha", str(tmp_path / "helper.json"))

    def written() -> dict[str, list[tuple[str, Any]]]:
        ws = load_workbook(tmp_path / "orders.xlsx")["주문장부"]
        return {
            str(ws.cell(n, 1).value): [
                (ws.cell(n, c).data_type, ws.cell(n, c).value) for c in range(2, 7)
            ]
            for n in (2, 3)
        }

    with use_clock(FixedClock(T0 + timedelta(minutes=1))):
        call_command("fake_helper", "alpha", str(tmp_path / "helper.json"), "--once")
    assert list(written().values()) == [[("s", text)] * 5] * 2
    assert _write(a).status == "done"

    with use_clock(FixedClock(T0 + timedelta(minutes=2))):  # 있는 줄 고쳐 쓰기
        line = {"id": first, "update_only": True, "cells": {"note": "=2+2"}}
        with with_tenant(a.tenant):
            again = jobs.create(Job.Kind.WRITE, {"sheet": "orders", "lines": [line]})
        call_command("fake_helper", "alpha", str(tmp_path / "helper.json"), "--once")
    assert written()[first][:3] == [("s", text), ("s", "=2+2"), ("s", text)]
    with with_tenant(a.tenant):
        again.refresh_from_db()
    assert again.status == "done" and again.result["lines"][first]["match"]


def test_open_writes_stay_reachable_past_recent_decisions(two_tenants: tuple[Seat, Seat]) -> None:
    """실패한 쓰기는 최근 결정 20건 밖으로 밀려도 따로 모여 두 단추를 쓸 수 있다."""
    a, _ = two_tenants
    m = _confirmed(a)
    with with_tenant(a.tenant):
        Write.objects.update(status=Write.Status.FAILED)
        later = T0 + timedelta(hours=1)
        Message.objects.bulk_create(
            Message(tenant=a.tenant, paste=m.paste, position=100 + n, text=f"다른 건 {n}",
                    state="skipped",
                    decided_at=later + timedelta(minutes=n))
            for n in range(25)
        )  # fmt: skip
    page = _writes(a)
    section = page[page.index('aria-label="쓰기 상태"') :]
    assert (
        '<dt class="sc-stat-label">실패</dt><dd class="sc-stat-value sc-tone-danger">1</dd>' in page
    )
    assert 'value="resend"' in section and f"?ask={m.id}" in section
    asked = _writes(a, f"?ask={m.id}")
    assert "되돌릴 수 없고" in asked and 'value="manual"' in asked and 'name="sure"' in asked
    assert "data-esc autofocus>그만두기" in asked


def test_manual_close_needs_the_confirm_step(two_tenants: tuple[Seat, Seat]) -> None:
    """「엑셀에 직접 넣음」은 확인 단계(sure)를 거치지 않으면 닫지 않는다."""
    a, _ = two_tenants
    m = _confirmed(a)
    r = a.client.post(a.url(f"m/{m.id}/"), {"action": "manual"})
    assert r.status_code == 400
    assert _write(a).status == "waiting" and _actions(a) == []
    r = a.client.post(a.url(f"m/{m.id}/"), {"action": "manual", "sure": "1"})
    assert r.status_code == 303 and _write(a).status == "manual"
