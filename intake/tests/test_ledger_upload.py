"""장부 파일 올리기: 탭별 머리 줄 → 「장부 칸 맞추기」, 번호를 고쳐 저장한 파일에서 다시 읽기."""

from __future__ import annotations

import io
import zipfile
from typing import TYPE_CHECKING, Any

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from openpyxl import Workbook
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.storage.models import StoredFile

from accounts.testing import Seat, assert_closed, seat
from connector import files, headers
from connector.models import Job, LedgerFile, SheetHeader
from connector.testing import bind_all

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse

pytestmark = pytest.mark.django_db(transaction=True)

URL = "settings/ledger-map/"
UPLOAD = URL + "upload/"

# 두 사용 예: 농자재(위에 제목 줄이 있다)와 사무용품.
FARM: dict[str, list[list[Any]]] = {
    "거래처": [["거래처 목록"], ["거래처코드", "상호", "전화번호"], ["C1", "가게", "010"]],
    "품목": [["품목코드", "품명", "단가"], ["P1", "상토", 12000]],
}
OFFICE: dict[str, list[list[Any]]] = {
    "거래처": [["업체코드", "상호", "담당자"], [1001, "문구점", "김"]],
    "품목": [["품번", "품명", "규격", "단위", "납품가"], [2001, "볼펜", "0.5", "EA", 300]],
}


def xlsx(sheets: dict[str, list[list[Any]]]) -> bytes:
    book = Workbook()
    book.remove(book.active)  # type: ignore[arg-type]
    for name, rows in sheets.items():
        sheet = book.create_sheet(name)
        for row in rows:
            sheet.append(row)
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def send(who: Seat, name: str, data: bytes) -> _MonkeyPatchedWSGIResponse:
    return who.client.post(who.url(UPLOAD), {"file": SimpleUploadedFile(name, data)})


def stored(who: Seat) -> dict[str, tuple[int, list[str]]]:
    with with_tenant(who.tenant):
        return {h.tab: (h.header_row, h.values) for h in SheetHeader.objects.all()}


def state(who: Seat) -> tuple[object, ...]:
    with with_tenant(who.tenant):
        return (
            stored(who),
            list(LedgerFile.objects.values_list("tab", "file_id", "uploaded_at")),
            list(StoredFile.objects.values_list("pk", "status")),
        )


@pytest.mark.parametrize(
    ("book", "expected"),
    [
        (
            FARM,
            {
                "거래처": (2, ["거래처코드", "상호", "전화번호"]),
                "품목": (1, ["품목코드", "품명", "단가"]),
            },
        ),
        (
            OFFICE,
            {
                "거래처": (1, ["업체코드", "상호", "담당자"]),
                "품목": (1, ["품번", "품명", "규격", "단위", "납품가"]),
            },
        ),
    ],
    ids=["farm", "office"],
)
def test_xlsx_headers_reach_the_map_screen(
    book: dict[str, list[list[Any]]], expected: dict[str, tuple[int, list[str]]]
) -> None:
    admin = seat("alpha", role="admin")
    assert send(admin, "장부.xlsx", xlsx(book)).status_code == 302
    assert stored(admin) == expected
    shown = admin.client.get(admin.url(URL)).context["sections"]
    assert [s.header.tab for s in shown] == list(expected)
    with with_tenant(admin.tenant):
        assert not Job.objects.exists()
        header = SheetHeader.objects.select_related("file").get(tab="품목")
        assert header.file is not None and header.file.uploaded_by == admin.user


def test_csv_tabs_accumulate_in_both_encodings_and_keep_only_the_last_file() -> None:
    admin = seat("alpha", role="admin")
    send(admin, "거래처.csv", "업체코드,상호,담당자\n1001,문구점,김\n".encode("cp949"))
    send(admin, "품목.csv", "﻿품번,품명,납품가\n2001,볼펜,300\n".encode())
    send(admin, "거래처.csv", "업체코드,상호\n1001,문구점\n".encode())
    assert stored(admin) == {
        "거래처": (1, ["업체코드", "상호"]),
        "품목": (1, ["품번", "품명", "납품가"]),
    }
    with with_tenant(admin.tenant):
        assert sorted(LedgerFile.objects.values_list("tab", flat=True)) == ["거래처", "품목"]
        assert StoredFile.objects.filter(status="ready").count() == 2


def test_the_notice_names_the_sections_an_upload_left_to_map() -> None:
    admin = seat("alpha", role="admin")
    send(admin, "거래처.csv", "업체코드,상호\n1001,문구점\n".encode())
    send(admin, "단가표.csv", "품번,품명\n2001,볼펜\n".encode())
    notice = admin.client.get(admin.url(URL)).context["toast"]
    assert notice["text"] == "단가표.csv 읽음 · 탭 1 · 새로 맞출 구역: 단가표"
    assert list(notice["link"]) == ["단가표 맞추기", "#lm-1-h"]

    send(admin, "장부.xlsx", xlsx(FARM))
    notice = admin.client.get(admin.url(URL)).context["toast"]
    assert notice["text"].endswith("새로 맞출 구역: 거래처, 품목")
    assert notice["link"][0] == "거래처 맞추기"


def test_an_upload_with_nothing_left_to_map_says_only_what_it_read() -> None:
    admin = seat("alpha", role="admin")
    bind_all(admin.tenant, "customers")
    send(admin, "customers.csv", "업체코드,상호\n1001,문구점\n".encode())
    notice = admin.client.get(admin.url(URL)).context["toast"]
    assert "새로 맞출" not in notice["text"]
    assert notice["link"] is None


def test_new_workbook_replaces_the_old_one_and_drops_its_missing_tabs() -> None:
    admin = seat("alpha", role="admin")
    send(admin, "단가.csv", "품번,단가\n1,2\n".encode())
    send(admin, "장부.xlsx", xlsx(OFFICE))
    send(admin, "장부.xlsx", xlsx({"품목": OFFICE["품목"]}))
    assert sorted(stored(admin)) == ["단가", "품목"]
    with with_tenant(admin.tenant):
        assert LedgerFile.objects.count() == 2


def test_tabs_the_helper_read_are_not_overwritten() -> None:
    admin = seat("alpha", role="admin")
    with with_tenant(admin.tenant):
        job = headers.request()
        job.status, job.result = (
            "done",
            {"headers": [{"tab": "품목", "header_row": 1, "values": ["도우미"]}]},
        )
        headers.follow(job)
    send(admin, "장부.xlsx", xlsx(OFFICE))
    assert stored(admin)["품목"] == (1, ["도우미"])
    assert "거래처" in stored(admin)


@pytest.mark.parametrize(
    ("name", "data", "error"),
    [
        ("장부.xlsx", b"PK\x03\x04 broken", "깨진 파일"),
        ("장부.xlsx", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"0" * 64, "암호"),
        ("장부.csv", b"a" * (files.MAX_BYTES + 1), "5MB"),
        ("장부.xlsx", xlsx({f"t{n}": [["a"]] for n in range(101)}), "탭은 100개"),
        ("장부.csv", b"a,b\x00\n", "깨진 파일"),
        ("장부.csv", b"\xff\xfe\xfd\n", "CP949"),
        ("장부.csv", b"", "읽을 줄이 없습니다"),
        ("장부.txt", b"a,b\n", ".xlsx 나 .csv"),
    ],
    ids=["broken", "encrypted", "too-big", "too-many-tabs", "nul", "encoding", "empty", "type"],
)
def test_bad_file_changes_nothing_and_says_why(name: str, data: bytes, error: str) -> None:
    admin = seat("alpha", role="admin")
    send(admin, "장부.xlsx", xlsx(OFFICE))
    before = state(admin)
    page = send(admin, name, data)
    assert page.status_code == 200
    [message] = page.context["errors"]
    assert error in message
    assert state(admin) == before


def test_row_and_unpacked_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    admin = seat("alpha", role="admin")
    monkeypatch.setattr(files, "MAX_ROWS", 2)
    assert send(admin, "가.csv", b"code,name\n1,a\n2,b\n").status_code == 302
    page = send(admin, "가.csv", b"code,name\n1,a\n2,b\n3,c\n")
    assert "2줄까지" in page.context["errors"][0]
    packed = io.BytesIO()
    with zipfile.ZipFile(packed, "w", zipfile.ZIP_DEFLATED) as zipped:
        zipped.writestr("xl/a.xml", b"0" * 2048)
    monkeypatch.setattr(files, "MAX_UNPACKED", 1024)
    page = send(admin, "장부.xlsx", packed.getvalue())
    assert "너무 큽니다" in page.context["errors"][0]


def reread(who: Seat, row: str, **headers_: str) -> _MonkeyPatchedWSGIResponse:
    section = who.client.get(who.url(URL)).context["sections"][0]
    data = {
        "action": "reread",
        "tab_0": section.header.tab,
        "was_0": "",
        "sig_0": section.sig,
        "read_0": str(section.header.header_row),
        "row_0": row,
        "kind_0": "",
    }
    return who.client.post(who.url(URL), data, **headers_)  # type: ignore[arg-type]


def test_changed_row_number_rereads_the_stored_file_without_a_job() -> None:
    admin = seat("alpha", role="admin")
    send(admin, "거래처.csv", "제목,,\n업체코드,상호,담당자\n".encode())
    assert stored(admin)["거래처"][0] == 2
    assert reread(admin, "1").status_code == 302
    assert stored(admin)["거래처"] == (1, ["제목"])
    answered = reread(admin, "2", HTTP_ACCEPT="application/json")
    assert answered.json() == {"tabs": ["거래처"], "status": "", "errors": []}
    assert stored(admin)["거래처"] == (2, ["업체코드", "상호", "담당자"])
    assert reread(admin, "2").status_code == 302  # 번호 그대로 — 모든 탭 다시 읽기
    with with_tenant(admin.tenant):
        assert not Job.objects.exists()


def test_confirmed_header_row_is_used_for_a_new_file() -> None:
    admin = seat("alpha", role="admin")
    bind_all(admin.tenant, "customers")
    send(admin, "customers.csv", "업체코드,상호\n1001,문구점\n".encode())
    assert stored(admin)["customers"] == (1, ["업체코드", "상호"])


def test_only_the_tenant_admin_uploads() -> None:
    admin = seat("alpha", role="admin")
    staff = seat("alpha", role="staff", email="staff@alpha.example.test")
    assert send(staff, "장부.xlsx", xlsx(OFFICE)).status_code == 403
    assert staff.client.get(staff.url(UPLOAD)).status_code == 403
    other = seat("bravo", role="admin")
    assert_closed(other, admin, [UPLOAD])
    assert other.client.post(admin.url(UPLOAD)).status_code == 403
    send(admin, "장부.xlsx", xlsx(OFFICE))
    assert stored(other) == {}


def test_a_rejected_upload_keeps_the_choices_on_screen() -> None:
    admin = seat("alpha", role="admin")
    send(admin, "거래처.csv", "업체코드,상호\n1001,문구점\n".encode())
    section = admin.client.get(admin.url(URL)).context["sections"][0]
    page = admin.client.post(
        admin.url(UPLOAD),
        {
            "file": SimpleUploadedFile("단가표.txt", b"a,b\n"),
            "tab_0": "거래처",
            "was_0": "",
            "sig_0": section.sig,
            "read_0": "1",
            "row_0": "1",
            "kind_0": "customers",
            "id_0": "A",
            "col_0_A": "",
            "col_0_B": "name",
        },
    )
    [shown] = page.context["sections"]
    assert (shown.kind, shown.id_col, shown.rows[1].field) == ("customers", "A", "name")


def test_refresh_keeps_the_choices_made_after_an_upload() -> None:
    admin = seat("alpha", role="admin")
    send(admin, "거래처.csv", "업체코드,상호\n1001,문구점\n".encode())
    with with_tenant(admin.tenant):
        headers.request()  # 읽기가 대기 중 — 두던 머리 글(올리기 전 = 없음)이 그대로 남는 때

    def section() -> Any:
        return admin.client.get(admin.url(URL)).context["sections"][0]

    picks = {"tab_0": "거래처", "was_0": "", "kind_0": "customers", "id_0": "A", "col_0_B": "name"}
    admin.client.post(admin.url(URL), picks | {"action": "keep", "sig_0": section().sig})

    for _ in range(2):  # 새로고침을 거듭해도 남는다(#341)
        shown = section()
        assert (shown.kind, shown.id_col) == ("customers", "A")
        assert {r.column: r.field for r in shown.rows if r.field} == {"B": "name"}
