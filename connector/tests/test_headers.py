"""머리 줄 읽기: `header` 일감 → 도우미가 탭·머리 줄 번호·머리 값만 보냄 → `SheetHeader`."""

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from django.test import override_settings
from openpyxl import Workbook
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import InvalidArgs

from accounts.testing import Seat
from axhelper.excel import FakeExcel, SheetMap
from axhelper.loop import Helper
from connector import api, headers, jobs
from connector.fake_helper import LocalServer, XlsxFile
from connector.models import Job, SheetHeader
from connector.testing import bind


@pytest.fixture(autouse=True)
def fake_helper_on() -> Iterator[None]:
    with override_settings(AX_FAKE_HELPER=True):
        yield


class Spy(LocalServer):
    """도우미가 서버로 보낸 본문을 모두 적는다."""

    sent: list[str]

    def __init__(self, seat: Seat) -> None:
        super().__init__(seat.tenant)
        self.sent = []

    def post(self, path: str, data: dict[str, Any], *, compress: bool = False) -> Any:
        self.sent.append(json.dumps(data, ensure_ascii=False, default=str))
        return super().post(path, data, compress=compress)


def _book() -> FakeExcel:
    return FakeExcel(
        {
            "거래처": {
                1: {"A": "거래처 장부"},
                3: {"A": "id", "B": "거래처", "C": "마을"},
                4: {"A": "C001", "B": "박말순", "C": "솔내읍"},
                5: {"A": "C002", "B": "김갑순", "C": "달뫼면"},
            },
            "품목": {1: {"A": "id", "B": "품목"}, 2: {"A": "F01", "B": "복합비료"}},
        }
    )


def _ask(seat: Seat, tab: str | None = None, header_row: int | None = None) -> Job:
    with with_tenant(seat.tenant):
        return headers.request(tab, header_row)


def _read(seat: Seat) -> dict[str, tuple[int, list[str]]]:
    with with_tenant(seat.tenant):
        return {h.tab: (h.header_row, h.values) for h in SheetHeader.objects.all()}


def _status(seat: Seat, job: Job) -> str:
    with with_tenant(seat.tenant):
        job.refresh_from_db()
        return job.status


def test_header_job_stores_every_tab_and_sends_no_other_cells(
    two_tenants: tuple[Seat, Seat],
) -> None:
    a, b = two_tenants
    server = Spy(a)
    job = _ask(a)

    assert Helper(server, _book(), {}).tick() == 1
    assert _status(a, job) == "done"
    assert _read(a) == {
        "거래처": (3, ["id", "거래처", "마을"]),
        "품목": (1, ["id", "품목"]),
    }
    assert _read(b) == {}
    sent = "".join(server.sent)
    for cell in ("거래처 장부", "C001", "박말순", "솔내읍", "김갑순", "F01", "복합비료"):
        assert cell not in sent


def test_mapped_header_row_wins_over_the_guess(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    sheet = SheetMap(tab="거래처", id_col="A", columns={"name": "B"}, header_row=1)
    bind(a.tenant, {"customers": sheet})
    _ask(a)

    Helper(LocalServer(a.tenant), _book(), {}).tick()
    assert _read(a)["거래처"] == (1, ["거래처 장부"])


def test_asking_again_with_a_number_reads_that_row_of_that_tab(
    two_tenants: tuple[Seat, Seat],
) -> None:
    a, _ = two_tenants
    sheet = SheetMap(tab="거래처", id_col="A", columns={"name": "B"}, header_row=3)
    bind(a.tenant, {"customers": sheet})
    helper = Helper(LocalServer(a.tenant), _book(), {})
    _ask(a)
    helper.tick()

    job = _ask(a, "거래처", 4)  # 고친 번호가 맞춤의 번호보다 먼저다
    helper.tick()
    assert _status(a, job) == "done"
    assert _read(a) == {
        "거래처": (4, ["C001", "박말순", "솔내읍"]),
        "품목": (1, ["id", "품목"]),
    }


def test_full_read_forgets_tabs_that_are_gone(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    excel = _book()
    helper = Helper(LocalServer(a.tenant), excel, {})
    _ask(a)
    helper.tick()

    del excel.book["품목"]
    _ask(a)
    helper.tick()
    assert list(_read(a)) == ["거래처"]


def test_asking_for_a_missing_tab_fails_the_job(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    job = _ask(a, "없는 탭", 1)

    Helper(LocalServer(a.tenant), _book(), {}).tick()
    assert _status(a, job) == "failed"
    assert _read(a) == {}


@pytest.mark.parametrize(("tab", "header_row"), [("거래처", None), (None, 2), ("거래처", 0)])
def test_request_needs_a_tab_and_a_row_number_together(
    two_tenants: tuple[Seat, Seat], tab: str | None, header_row: int | None
) -> None:
    with pytest.raises(InvalidArgs):
        _ask(two_tenants[0], tab, header_row)


@pytest.mark.parametrize(
    "result",
    [
        {},
        {"headers": [{"tab": "", "header_row": 1, "values": []}]},
        {"headers": [{"tab": "거래처", "header_row": 0, "values": []}]},
        {"headers": [{"tab": "거래처", "header_row": 1, "values": [1]}]},
        {"headers": [{"tab": "거래처", "header_row": 1, "values": ["가" * 101]}]},
    ],
)
def test_malformed_report_is_refused_and_nothing_is_kept(
    two_tenants: tuple[Seat, Seat], result: dict[str, Any]
) -> None:
    a, _ = two_tenants
    job = _ask(a)
    with with_tenant(a.tenant):
        (claimed,) = jobs.claim()
        report = {"attempt": claimed.attempts, "outcome": "done", "result": result}
        with pytest.raises(InvalidArgs):
            api.do_result(job.id, report)
    assert _status(a, job) == "leased"
    assert _read(a) == {}


def test_review_helper_reads_headers_from_an_xlsx(
    two_tenants: tuple[Seat, Seat], tmp_path: Path
) -> None:
    a, _ = two_tenants
    book = Workbook()
    ws = book.worksheets[0]
    ws.title = "거래처"
    ws.append(["거래처 장부"])
    ws.append(["id", "거래처", "마을"])
    ws.append(["C001", "박말순", "솔내읍"])
    path = tmp_path / "book.xlsx"
    book.save(path)
    _ask(a)

    Helper(LocalServer(a.tenant), XlsxFile(str(path)), {}).tick()
    assert _read(a) == {"거래처": (2, ["id", "거래처", "마을"])}
