"""장부 칸 맞추기 브라우저 시험: 제안 → 고르고 확인 → 판 오름 → 도우미가 받는 맞춤."""

from __future__ import annotations

import pytest
from playwright.sync_api import Page, expect
from pytest_django.live_server_helper import LiveServer
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import with_tenant

from accounts.testing import Seat, seat
from axhelper.excel import FakeExcel, SheetMap
from axhelper.loop import Helper as HelperLoop
from conftest import HeldScript
from connector import mapping
from connector.api import do_map
from connector.fake_helper import LocalServer
from connector.models import Helper, Job
from connector.testing import bind
from intake.tests.test_ledger_map import (
    answer,
    answer_sheets,
    arrive,
    post,
    read,
    sheet,
    suggest,
)

pytestmark = [pytest.mark.e2e, pytest.mark.timeout(3, func_only=True)]


@pytest.fixture
def admin(transactional_db: None) -> Seat:
    who = seat("alpha", role="admin")
    read(who)
    suggest(who, answer(("B", "name"), ("C", "phone")))
    return who


def _open(page: Page, live_server: LiveServer, who: Seat) -> None:
    page.context.add_cookies(
        [{"name": "sessionid", "value": who.client.cookies["sessionid"].value,
          "url": live_server.url}]
    )  # fmt: skip
    page.goto(live_server.url + who.url("settings/ledger-map/"))


def test_candidates_then_confirm(page: Page, live_server: LiveServer, admin: Seat) -> None:
    _open(page, live_server, admin)
    expect(page.get_by_text("맞춤 없음 · 확인하면 판 1")).to_be_visible()
    expect(page.get_by_label("종류")).to_have_value("customers")
    expect(page.get_by_label("머리 줄 번호")).to_have_value("1")
    phone = page.get_by_role("combobox", name="전화번호 앱 칸")
    expect(phone).to_have_value("phone")
    expect(page.get_by_text("AI 제안", exact=True)).to_have_count(2)

    # Tab 순서 = 표 순서
    page.get_by_role("combobox", name="거래처코드 앱 칸").focus()
    for head in ("상호", "전화번호", "메모"):
        page.keyboard.press("Tab")
        expect(page.get_by_role("combobox", name=f"{head} 앱 칸")).to_be_focused()

    page.get_by_role("combobox", name="메모 앱 칸").select_option("address")
    expect(page.get_by_text("관리자", exact=True).last).to_be_visible()
    page.get_by_role("button", name="확인").click()
    expect(page.get_by_role("status").filter(has_text="판 1 확인됨")).to_be_visible()
    with with_tenant(admin.tenant):
        assert mapping.version() == 1
        assert do_map()["sheets"]["customers"]["columns"] == {
            "name": "B",
            "phone": "C",
            "address": "D",
        }


def test_extra_column_and_role(page: Page, live_server: LiveServer, admin: Seat) -> None:
    page.set_viewport_size({"width": 390, "height": 844})
    _open(page, live_server, admin)
    field = page.get_by_role("combobox", name="메모 앱 칸")
    role = page.get_by_role("combobox", name="메모 역할")
    expect(role).to_be_disabled()
    field.select_option("extra")
    expect(page.get_by_text("이름 「메모」")).to_be_visible()
    field.focus()
    page.keyboard.press("Tab")
    expect(role).to_be_focused()
    field_box, role_box = field.bounding_box(), role.bounding_box()
    assert field_box and role_box and role_box["y"] >= field_box["y"] + field_box["height"]
    page.get_by_role("button", name="확인").click()
    expect(page.get_by_role("status").filter(has_text="판 1 확인됨")).to_be_visible()

    hint = page.locator("[data-version]")
    expect(hint).to_have_text("1")
    role.select_option("twin")
    expect(hint).to_have_text("1")
    page.get_by_role("button", name="확인").click()
    expect(
        page.get_by_role("status").filter(has_text="판 1 그대로 확인됨 · 역할 저장됨")
    ).to_be_visible()
    expect(role).to_have_value("twin")
    field.select_option("")
    expect(page.locator("[data-version]")).to_have_text("2")


def test_narrow_screen_and_reread(page: Page, live_server: LiveServer, admin: Seat) -> None:
    with with_tenant(admin.tenant):
        Helper.objects.create(client_id="helper", seen_at=now())
    page.set_viewport_size({"width": 390, "height": 844})
    _open(page, live_server, admin)
    row = page.get_by_role("list", name="거래처 칸").get_by_role("listitem").nth(1)
    head, pick = row.get_by_text("상호").first, row.get_by_role("combobox", name="상호 앱 칸")
    expect(pick).to_be_visible()
    head_box, pick_box = head.bounding_box(), pick.bounding_box()
    assert head_box and pick_box and pick_box["y"] >= head_box["y"] + head_box["height"]
    assert page.evaluate("document.documentElement.scrollWidth - window.innerWidth") <= 0

    number = page.get_by_label("머리 줄 번호")
    number.fill("2")
    number.dispatch_event("change")
    expect(page.get_by_text("다시 읽는 중")).to_be_visible()
    with with_tenant(admin.tenant):
        assert {"tab": "거래처", "header_row": 2} in [j.payload for j in Job.objects.all()]

    # 종류를 바꾸면 그 종류의 앱 칸으로 바뀌고 고른 것이 비워진다
    page.get_by_label("종류").select_option("products")
    expect(page.get_by_role("combobox", name="상호 앱 칸")).to_have_value("")


def test_reread_shows_the_new_header_without_reloading(
    page: Page, live_server: LiveServer, admin: Seat
) -> None:
    with with_tenant(admin.tenant):
        Helper.objects.create(seen_at=now())
    page.clock.install()  # 되묻는 간격은 시계를 당겨 넘긴다
    _open(page, live_server, admin)
    page.get_by_role("combobox", name="메모 앱 칸").select_option("address")
    page.get_by_role("button", name="머리 줄 다시 읽기").click()
    expect(page.get_by_text("머리 줄 읽기 일감 보냄 · 도우미 대기")).to_be_visible()
    page.evaluate("window.notReloaded = true")

    excel = FakeExcel(
        {"거래처": {1: {"A": "거래처코드", "B": "가게 이름", "C": "전화번호", "D": "메모"}}}
    )
    HelperLoop(LocalServer(admin.tenant), excel, {}).tick()
    page.clock.run_for(1000)

    expect(page.get_by_role("combobox", name="가게 이름 앱 칸")).to_be_visible()
    expect(page.locator("[data-say]")).to_have_text("머리 줄을 읽었습니다")
    expect(page.get_by_role("combobox", name="메모 앱 칸")).to_have_value("address")
    expect(page.get_by_role("combobox", name="전화번호 앱 칸")).to_have_value("phone")
    assert page.evaluate("window.notReloaded")
    with with_tenant(admin.tenant):
        assert Job.objects.count() == 1


def test_confirmed_map_without_a_read_header_fits_a_narrow_screen(
    page: Page, live_server: LiveServer, transactional_db: None
) -> None:
    who = seat("alpha", role="admin")
    columns = {"name": "B", "phone": "C"}
    bind(who.tenant, {"customers": SheetMap(tab="거래처", id_col="A", columns=columns)})
    with with_tenant(who.tenant):
        Helper.objects.create(client_id="helper", seen_at=now())
    page.set_viewport_size({"width": 390, "height": 844})
    _open(page, live_server, who)
    expect(page.get_by_role("list", name="거래처 칸").get_by_role("listitem")).to_have_count(2)
    assert page.evaluate("document.documentElement.scrollWidth - window.innerWidth") <= 0
    page.get_by_role("button", name="머리 줄 읽기").click()
    expect(page.get_by_text("머리 줄 읽기 일감 보냄 · 도우미 대기")).to_be_visible()


def test_the_answer_appears_by_itself_and_keeps_what_was_picked(
    page: Page, live_server: LiveServer, transactional_db: None
) -> None:
    who = seat("alpha", role="admin")
    read(who, tab="가격표", values=["품번", "품명"])
    read(who)
    page.clock.install()
    _open(page, live_server, who)  # 화면이 일감을 남긴다
    expect(page.get_by_text("AI 제안 찾는 중")).to_be_visible()
    page.evaluate("window.notReloaded = true")
    page.get_by_label("장부 파일").set_input_files(
        files={"name": "장부.csv", "mimeType": "text/csv", "buffer": b"a,b"}
    )
    mine = page.get_by_role("region", name="거래처")
    mine.get_by_label("종류").select_option("customers")  # 종류만 고른 것
    mine.get_by_role("combobox", name="메모 앱 칸").select_option("address")  # 칸 하나를 바꾼 것
    mine.get_by_role("combobox", name="메모 앱 칸").focus()

    arrive(
        answer_sheets(
            sheet("가격표", "products", "A", ("B", "name")),
            sheet("거래처", "customers", "A", ("B", "name"), ("D", "phone")),
        )
    )
    page.clock.run_for(3000)

    expect(page.locator("[data-say]")).to_have_text("AI 제안을 다 찾았습니다")
    expect(page.get_by_text("AI 제안 찾는 중")).to_have_count(0)
    expect(mine.get_by_role("combobox", name="상호 앱 칸")).to_have_value("name")
    # 시트 차례가 바뀌어도 초점은 같은 탭의 같은 칸에 남는다
    expect(mine.get_by_role("combobox", name="메모 앱 칸")).to_be_focused()
    expect(mine.get_by_role("combobox", name="메모 앱 칸")).to_have_value("address")
    assert page.evaluate("window.notReloaded")
    assert page.get_by_label("장부 파일").evaluate("e => e.files.length") == 1


def test_a_cleared_suggestion_stays_cleared_when_the_answer_appears(
    page: Page, live_server: LiveServer, admin: Seat
) -> None:
    read(admin, tab="메모장", values=["제목", "내용"])
    page.clock.install()
    _open(page, live_server, admin)
    phone = page.get_by_role("combobox", name="전화번호 앱 칸")
    phone.select_option("")
    arrive(answer_sheets(sheet("메모장", "products", "A", ("B", "name"))))
    page.clock.run_for(3000)

    expect(page.get_by_role("combobox", name="내용 앱 칸")).to_have_value("name")
    expect(phone).to_have_value("")


def test_the_answer_survives_a_rejected_upload(
    page: Page, live_server: LiveServer, transactional_db: None
) -> None:
    """올리기 오류 화면(…/upload/)에서 답이 와도 제안이 보이고, 다시 올려도 남는다(#402)."""
    who = seat("alpha", role="admin")
    read(who)
    page.clock.install()
    _open(page, live_server, who)
    file = page.get_by_label("장부 파일")
    file.set_input_files(files={"name": "장부.txt", "mimeType": "text/plain", "buffer": b"a"})
    page.get_by_role("button", name="올리기").click()
    expect(page.get_by_text(".xlsx 나 .csv 파일을 올리세요")).to_be_visible()

    arrive(answer(("B", "name"), ("C", "phone")))
    page.clock.run_for(3000)
    phone = page.get_by_role("combobox", name="전화번호 앱 칸")
    expect(page.locator("[data-say]")).to_have_text("AI 제안을 다 찾았습니다")
    expect(phone).to_have_value("phone")

    csv = "거래처코드,상호,전화번호,메모\nC001,선우길,010-0000-0000,-\n".encode()
    file.set_input_files(files={"name": "거래처.csv", "mimeType": "text/csv", "buffer": csv})
    page.get_by_role("button", name="올리기").click()
    expect(page.get_by_text("거래처.csv 읽음")).to_be_visible()
    expect(phone).to_have_value("phone")


def _open_before_script(page: Page, live_server: LiveServer, who: Seat, held: HeldScript) -> None:
    page.context.add_cookies(
        [{"name": "sessionid", "value": who.client.cookies["sessionid"].value,
          "url": live_server.url}]
    )  # fmt: skip
    held.hold()
    page.goto(live_server.url + who.url("settings/ledger-map/"), wait_until="commit")


def test_kind_picked_before_the_script_opens_its_fields(
    page: Page, live_server: LiveServer, transactional_db: None, slow_js: HeldScript
) -> None:
    who = seat("alpha", role="admin")
    read(who)
    _open_before_script(page, live_server, who, slow_js)
    page.get_by_label("종류").select_option("customers")
    expect(page.get_by_label("머리 줄 번호")).to_be_disabled()  # 아직 스크립트 전이다
    slow_js.release()

    expect(page.get_by_label("머리 줄 번호")).to_be_enabled()
    expect(page.get_by_label("코드 열")).to_be_enabled()
    expect(page.get_by_role("list", name="거래처 칸")).to_be_visible()
    expect(page.get_by_role("combobox", name="메모 역할")).to_be_visible()
    expect(page.locator("[data-version]")).to_have_text("1")  # 고른 것은 다음 판이다
    page.get_by_role("combobox", name="메모 앱 칸").select_option("address")


def test_a_saved_map_is_untouched_when_the_script_arrives_late(
    page: Page, live_server: LiveServer, transactional_db: None, slow_js: HeldScript
) -> None:
    who = seat("alpha", role="admin")
    read(who)
    assert post(who, col_0_D="extra", role_0_D="twin").status_code == 302
    _open_before_script(page, live_server, who, slow_js)
    expect(page.get_by_role("button", name="확인")).to_be_visible()
    # 값·꺼짐·숨김·출처 글을 스크립트 전후로 견준다
    shown = """() => [...document.querySelectorAll(
        'form[data-ledger-map] :is(input:not([type=file]), select, [data-source], [data-version])'
    )].map((e) => [e.name, e.value, e.disabled, e.closest('[hidden]') !== null, e.textContent])"""
    drawn = page.evaluate(shown)
    posts = _posts(page)
    slow_js.release()
    page.wait_for_load_state()  # ax.js 가 돈 뒤다

    assert page.evaluate(shown) == drawn
    expect(page.get_by_role("combobox", name="메모 역할")).to_have_value("twin")
    expect(page.get_by_role("combobox", name="상호 앱 칸")).to_have_value("name")
    expect(page.get_by_label("코드 열")).to_have_value("A")
    assert posts == []


def _posts(page: Page) -> list[str]:
    sent: list[str] = []
    page.on("request", lambda r: sent.append(r.method) if r.method == "POST" else None)
    return sent


def _row_jobs(who: Seat) -> list[dict[str, object]]:
    with with_tenant(who.tenant):
        return [j.payload for j in Job.objects.all() if "header_row" in j.payload]


def test_a_row_number_changed_before_the_script_rereads_once(
    page: Page, live_server: LiveServer, admin: Seat, slow_js: HeldScript
) -> None:
    with with_tenant(admin.tenant):
        Helper.objects.create(client_id="helper", seen_at=now())
    _open_before_script(page, live_server, admin, slow_js)
    posts = _posts(page)
    number = page.get_by_label("머리 줄 번호")
    number.press("ArrowUp")  # 화살표는 초점을 둔 채 값이 굳는다
    expect(number).to_have_value("2")
    slow_js.release()

    expect(page.get_by_text("다시 읽는 중")).to_be_visible()
    number.press("Tab")
    assert posts == ["POST"]
    assert _row_jobs(admin) == [{"tab": "거래처", "header_row": 2}]


def test_a_row_number_still_being_typed_is_sent_when_it_is_done(
    page: Page, live_server: LiveServer, admin: Seat, slow_js: HeldScript
) -> None:
    with with_tenant(admin.tenant):
        Helper.objects.create(client_id="helper", seen_at=now())
    _open_before_script(page, live_server, admin, slow_js)
    posts = _posts(page)
    number = page.get_by_label("머리 줄 번호")
    number.fill("2")
    slow_js.release()
    page.wait_for_load_state()
    assert posts == []

    number.press("Tab")
    expect(page.get_by_text("다시 읽는 중")).to_be_visible()
    assert posts == ["POST"]
