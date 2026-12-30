"""도우미 없이 시작하기 한 줄기(사무용품 파일).

관리자: 올리기 → 칸 맞추기 확인. 직원: 주문 붙여 넣기·확인 → 쓰기 대기 → 내려받기 → 닫기.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from playwright.sync_api import Page, expect
from pytest_django.live_server_helper import LiveServer
from sandcorp_kit.core.context import with_tenant

from accounts.testing import Seat, seat
from intake import flows
from intake.models import Message
from intake.tests.test_ledger_copy import OFFICE_MAP, confirm
from intake.tests.test_ledger_upload import send

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.timeout(3, func_only=True),
    pytest.mark.usefixtures("recorded_drafts"),
]

OFFICE = Path(__file__).parent / "data" / "office.xlsx"
ORDER = "[해든문구] [오전 9:00] 볼펜 20EA"

# 탭: (종류, 코드 열, {장부 머리: 앱 칸}). 주문 탭에는 코드(id) 열이 없다.
MAP: dict[str, tuple[str, str, dict[str, str]]] = {
    "거래처": ("customers", "A", {"상호": "name", "담당자": "contact"}),
    "품목": ("products", "A", {"품명": "name", "규격": "spec", "단위": "unit", "납품가": "price"}),
    "주문": (
        "orders",
        "",
        {
            "접수일": "received_at",
            "업체코드": "customer_code",
            "품번": "code",
            "수량": "qty",
            "단위": "unit",
            "납품일": "delivery_date",
        },
    ),
}


def _as(page: Page, live_server: LiveServer, who: Seat, path: str) -> None:
    page.context.add_cookies(
        [{"name": "sessionid", "value": who.client.cookies["sessionid"].value,
          "url": live_server.url}]
    )  # fmt: skip
    page.goto(live_server.url + who.url(path))


def test_admin_uploads_the_office_file_and_confirms_the_columns(
    page: Page, live_server: LiveServer, transactional_db: None
) -> None:
    admin = seat("alpha", role="admin")
    _as(page, live_server, admin, "settings/ledger-map/")
    page.get_by_label("장부 파일").set_input_files(OFFICE)
    # 종류를 고르면 코드 열이 켜지는 것은 defer 스크립트 몫이다 — 새 화면이 다 뜬 뒤에 고른다.
    with page.expect_navigation():
        page.get_by_role("button", name="올리기").click()
    for tab, (kind, id_col, columns) in MAP.items():
        sheet = page.get_by_role("region", name=tab, exact=True)
        sheet.get_by_label("종류").select_option(kind)
        sheet.get_by_label("코드 열").select_option(id_col)
        for head, field in columns.items():
            sheet.get_by_role("combobox", name=f"{head} 앱 칸").select_option(field)
    page.get_by_role("button", name="확인").click()
    expect(page.get_by_role("status").filter(has_text="판 1 확인됨")).to_be_visible()
    expect(page.locator("[data-origin]").first).to_contain_text("파일")


@pytest.fixture
def staff(transactional_db: None) -> Seat:
    """같은 파일을 올려 맞춤까지 확인한 테넌트의 직원."""
    admin = seat("alpha", role="admin")
    assert send(admin, "office.xlsx", OFFICE.read_bytes()).status_code == 302
    assert confirm(admin, OFFICE_MAP).status_code == 302
    return seat("alpha", role="staff")


@pytest.fixture
def confirmed(staff: Seat) -> Seat:
    """주문 한 건을 붙여 넣고 확인해 둔 직원."""
    assert staff.client.post(staff.url(), {"text": ORDER}).status_code == 303
    with with_tenant(staff.tenant):
        message = Message.objects.get()
        form = flows.of(message).confirm_form(message)
    r = staff.client.post(staff.url(f"m/{message.pk}/"), dict(form.lists()))
    assert r.status_code == 303
    return staff


def test_staff_takes_an_order(page: Page, live_server: LiveServer, staff: Seat) -> None:
    _as(page, live_server, staff, "")
    page.locator("#paste").fill(ORDER)
    page.get_by_role("button", name="건별로 나누기").click()
    button = page.locator('button[name="action"][value="confirm"]')
    button.click()
    expect(button).to_have_count(0)
    page.get_by_role("link", name=re.compile("^쓰기 상태")).first.click()
    writes = page.get_by_role("list", name="쓰기").get_by_role("listitem")
    expect(writes).to_contain_text("볼펜")


def test_staff_downloads_and_closes_it(
    page: Page, live_server: LiveServer, confirmed: Seat
) -> None:
    _as(page, live_server, confirmed, "writes/")
    with page.expect_download() as download:
        page.get_by_role("link", name="엑셀로 내려받기").click()
    assert download.value.suggested_filename.endswith(".xlsx")
    bulk = page.get_by_role("link", name="직접 넣음 여럿 닫기")
    bulk.click()
    page.get_by_role("alertdialog").get_by_role("link", name="그만두기").click()
    expect(bulk).to_be_focused()
    bulk.click()
    page.get_by_role("alertdialog").get_by_role("button", name="닫기").click()
    expect(page.get_by_role("status").filter(has_text="1건 직접 넣음으로 닫음")).to_be_visible()
