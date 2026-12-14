"""「장부 칸 맞추기」 화면: AI 제안은 후보일 뿐이고, 확인해야 판이 오르고 도우미가 받는다."""

from __future__ import annotations

import json
from datetime import timedelta
from typing import TYPE_CHECKING

import pytest
from sandcorp_kit.ai.providers import JSON, FakeProvider, LlmResponse, Usage
from sandcorp_kit.ai.slots import llm_provider
from sandcorp_kit.core import shutdown, worker
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import InvalidArgs

from accounts.testing import Seat, assert_closed, seat
from axhelper.excel import SheetMap
from connector import headers, jobs, mapping, snapshots
from connector.api import do_map
from connector.models import ColumnMap, Helper, Job, SheetBinding, SheetHeader
from connector.testing import bind
from intake.models import LedgerEntry

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse

    from intake.ledger_map_page import Section

pytestmark = pytest.mark.django_db(transaction=True)

URL = "settings/ledger-map/"
HEAD = ["거래처코드", "상호", "전화번호", "메모"]


def read(who: Seat, tab: str = "거래처", values: list[str] = HEAD, row: int = 1) -> None:
    with with_tenant(who.tenant):
        SheetHeader.objects.update_or_create(
            tab=tab, defaults={"values": values, "header_row": row, "read_at": now()}
        )


def answer(*columns: tuple[str, str]) -> FakeProvider:
    data: dict[str, JSON] = {
        "sheets": [
            {
                "tab": "거래처",
                "kind": "customers",
                "id_column": "A",
                "columns": [{"column": c, "field": f} for c, f in columns],
            }
        ]
    }
    return FakeProvider().script(
        LlmResponse(text=json.dumps(data), usage=Usage(input=40, output=10), model="m", json=data)
    )


def suggest(who: Seat, fake: FakeProvider) -> None:
    """화면을 열어 일감을 남기고 워커를 한 바퀴 돌린다."""
    assert who.client.get(who.url(URL)).status_code == 200
    with llm_provider.override({"fake": fake}):
        worker.run_once("test")


def form(**changes: str) -> dict[str, str]:
    """화면에 보인 값 그대로(시트 하나) + 바꾼 것."""
    return {
        "action": "confirm",
        "tab_0": "거래처",
        "kind_0": "customers",
        "row_0": "1",
        "id_0": "A",
        "col_0_B": "name",
        "col_0_C": "phone",
        "col_0_D": "",
    } | changes


def post(who: Seat, **changes: str) -> _MonkeyPatchedWSGIResponse:
    page = who.client.get(who.url(URL))
    section = page.context["sections"][0]
    data = form(
        was_0=section.binding.kind if section.binding else "",
        sig_0=section.sig,
        base_0=section.base,
    )
    return who.client.post(who.url(URL), data | changes)


def test_ai_answer_only_fills_candidates() -> None:
    admin = seat("alpha", role="admin")
    read(admin)
    fake = answer(("B", "name"), ("C", "phone"), ("D", "없는칸"))
    suggest(admin, fake)

    page = admin.client.get(admin.url(URL))
    section = page.context["sections"][0]
    assert (section.kind, section.id_col) == ("customers", "A")
    assert [(r.column, r.field, r.source) for r in section.rows] == [
        ("A", "", ""),
        ("B", "name", "ai"),
        ("C", "phone", "ai"),
        ("D", "", ""),
    ]
    assert "맞춤 없음 · 확인하면 판 1" in page.content.decode()
    with with_tenant(admin.tenant):
        assert mapping.version() == 0
        assert do_map() == {"version": 0, "sheets": {}}
        assert mapping.confirmed_fields("customers") is None
        assert LedgerEntry.objects.get(action=LedgerEntry.Action.AI_SUGGESTED).data["found"] == 2
    # 같은 머리 줄에는 다시 묻지 않는다
    suggest(admin, fake)
    assert len(fake.requests) == 1


def test_unconfirmed_candidates_reach_neither_the_copy_nor_the_helper() -> None:
    admin = seat("alpha", role="admin")
    read(admin)
    suggest(admin, answer(("B", "name"), ("C", "phone")))
    bind(admin.tenant, {"orders": SheetMap(tab="주문", id_col="A", columns={"code": "B"})})
    with with_tenant(admin.tenant):
        # 확인한 시트에 남은 후보 열
        ColumnMap.objects.create(
            kind="orders", header="수량", column="C", model_field="quantity", source="ai"
        )
        with pytest.raises(InvalidArgs):
            snapshots.receive("customers", "d1", [{"row": 2, "id": "C1", "values": {}}])
        row = {"row": 2, "id": "O1", "values": {"code": "P1", "quantity": 3}}
        assert snapshots.receive("orders", "d1", [row]) is not None
        assert [v for _, v in snapshots.rows("orders")] == [{"code": "P1"}]
        assert list(mapping.sheets()) == ["orders"]
        assert mapping.sheets()["orders"]["columns"] == {"code": "B"}
        line = {"id": "C1", "new_only": True, "cells": {"name": "가게"}}
        customer = jobs.create(Job.Kind.WRITE, {"sheet": "customers", "lines": [line]})
        assert "map" not in customer.payload
        order = jobs.create(Job.Kind.WRITE, {"sheet": "orders", "lines": [line]})
        assert order.payload["map"]["columns"] == {"code": "B"}


def test_confirm_raises_the_version_the_helper_downloads() -> None:
    admin = seat("alpha", role="admin")
    read(admin)
    suggest(admin, answer(("B", "name"), ("C", "phone")))

    done = post(admin, col_0_C="", col_0_D="phone")
    assert done.status_code == 302
    with with_tenant(admin.tenant):
        assert do_map() == {
            "version": 1,
            "sheets": {
                "customers": {
                    "tab": "거래처",
                    "id_col": "A",
                    "header_row": 1,
                    "columns": {"name": "B", "phone": "D"},
                }
            },
        }
        sources = dict(ColumnMap.objects.values_list("column", "source"))
    assert (sources["B"], sources["D"]) == ("ai", "admin")
    assert "판 1 확인됨" in admin.client.get(admin.url(URL)).content.decode()
    # 아무것도 바꾸지 않은 확인은 판 그대로
    assert post(admin, col_0_C="", col_0_D="phone").status_code == 302
    with with_tenant(admin.tenant):
        assert mapping.version() == 1
    assert "판 1 그대로 확인됨" in admin.client.get(admin.url(URL)).content.decode()
    assert post(admin, col_0_C="phone", col_0_D="").status_code == 302
    with with_tenant(admin.tenant):
        assert mapping.version() == 2


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"col_0_B": ""}, "필수 앱 칸 「이름」이 비었습니다"),
        ({"col_0_C": "name"}, "앱 칸 「이름」이 B열 · C열에 겹칩니다"),
        ({"id_0": ""}, "코드 열이 비었습니다"),
        ({"row_0": "2"}, "머리 줄을 다시 읽어야 합니다"),
        ({"sig_0": "old"}, "머리 줄이 바뀌었습니다"),
        ({"kind_0": ""}, "맞출 시트의 종류를 고르세요"),
    ],
)
def test_confirm_refuses(changes: dict[str, str], message: str) -> None:
    admin = seat("alpha", role="admin")
    read(admin)
    response = post(admin, **changes)
    assert response.status_code == 200
    assert any(message in e for e in response.context["errors"])
    with with_tenant(admin.tenant):
        assert not SheetBinding.objects.filter(version__gt=0).exists()


def test_ai_fills_only_blank_columns_of_a_confirmed_sheet() -> None:
    admin = seat("alpha", role="admin")
    bind(admin.tenant, {"customers": SheetMap(tab="거래처", id_col="A", columns={"name": "B"})})
    read(admin)
    suggest(admin, answer(("B", "phone"), ("C", "phone"), ("D", "name")))
    with with_tenant(admin.tenant):
        maps = {m.column: (m.model_field, bool(m.confirmed_at)) for m in ColumnMap.objects.all()}
        assert maps == {"B": ("name", True), "C": ("phone", False)}
        assert do_map()["sheets"]["customers"]["columns"] == {"name": "B"}
        assert mapping.version() == 1


def test_a_sheet_left_unmapped_is_not_asked_again() -> None:
    admin = seat("alpha", role="admin")
    read(admin)
    read(admin, tab="메모장", values=["제목", "내용"])
    fake = answer(("B", "name"))
    suggest(admin, fake)
    with with_tenant(admin.tenant):
        assert mapping.version() == 0
    page = admin.client.get(admin.url(URL))
    shown = {f"tab_{i}": s.header.tab for i, s in enumerate(page.context["sections"])}
    assert shown == {"tab_0": "거래처", "tab_1": "메모장"}
    first = page.context["sections"][0]
    assert post(admin, was_0=first.binding.kind, tab_1="메모장", kind_1="",
                sig_1=page.context["sections"][1].sig).status_code == 302  # fmt: skip
    suggest(admin, fake)
    assert len(fake.requests) == 1


def test_changed_header_drops_the_old_candidates() -> None:
    admin = seat("alpha", role="admin")
    read(admin)
    suggest(admin, answer(("B", "name")))
    read(admin, values=["코드", "주소"])
    admin.client.get(admin.url(URL))
    with with_tenant(admin.tenant):
        assert not SheetBinding.objects.exists()
        assert not ColumnMap.objects.exists()


def test_import_replaces_candidates() -> None:
    admin = seat("alpha", role="admin")
    read(admin)
    suggest(admin, answer(("B", "name")))
    bind(admin.tenant, {"customers": SheetMap(tab="거래처", id_col="A", columns={"name": "C"})})
    with with_tenant(admin.tenant):
        assert do_map()["sheets"]["customers"]["columns"] == {"name": "C"}


def test_reread_queues_a_job_and_shows_the_helper_is_off() -> None:
    admin = seat("alpha", role="admin")
    empty = admin.client.get(admin.url(URL)).content.decode()
    assert "읽은 머리 줄이 없습니다." in empty
    with with_tenant(admin.tenant):
        Helper.objects.create(seen_at=now() - timedelta(hours=1))
    first = admin.client.post(admin.url(URL), {"action": "reread"})
    assert (first.status_code, first["Location"]) == (302, admin.url(URL))
    admin.client.post(admin.url(URL), {"action": "reread"})  # 대기 중이면 더 만들지 않는다
    page = admin.client.get(admin.url(URL)).content.decode()
    assert "머리 줄 읽기 대기 · 도우미 꺼짐 · 마지막 응답" in page
    assert "다시 보기" in page
    state = admin.client.get(admin.url(URL), headers={"accept": "application/json"}).json()
    assert (state["pending"], state["wait"]) == (True, False)  # 꺼진 도우미는 기다리지 않는다
    with with_tenant(admin.tenant):
        assert [j.payload for j in Job.objects.all()] == [{}]


def test_without_a_helper_no_header_read_is_asked_and_the_upload_leads() -> None:
    admin = seat("alpha", role="admin")
    page = admin.client.get(admin.url(URL)).content.decode()
    assert 'value="reread"' not in page  # 누르면 고른 파일만 잃는다(#386)
    assert 'sc-btn--accent">올리기</button>' in page
    assert admin.client.post(admin.url(URL), {"action": "reread"}).status_code == 302
    with with_tenant(admin.tenant):
        assert not Job.objects.exists()
        headers.request()  # 전에 만든 일감 — 읽을 도우미가 없어 끝나지 않는다
    assert "머리 줄 읽기 대기" not in admin.client.get(admin.url(URL)).content.decode()
    state = admin.client.get(admin.url(URL), headers={"accept": "application/json"}).json()
    assert (state["pending"], state["status"]) == (False, "")


def test_changed_row_number_rereads_that_tab_only() -> None:
    admin = seat("alpha", role="admin")
    read(admin)
    with with_tenant(admin.tenant):
        Helper.objects.create(client_id="helper", seen_at=now())
    response = post(admin, action="reread", row_0="3")
    assert response.status_code == 302
    assert "다시 읽는 중" in admin.client.get(admin.url(URL)).content.decode()
    with with_tenant(admin.tenant):
        assert [j.payload for j in Job.objects.all()] == [{"tab": "거래처", "header_row": 3}]
        assert not SheetBinding.objects.filter(version__gt=0).exists()


def test_picks_survive_refreshes_until_confirmed() -> None:
    admin = seat("alpha", role="admin")
    read(admin)
    post(admin, action="reread", read_0="1", col_0_C="", col_0_D="phone")

    def shown() -> tuple[str, dict[str, str]]:
        section = admin.client.get(admin.url(URL)).context["sections"][0]
        return section.row_number, {r.column: r.field for r in section.rows if r.field}

    picked = {"B": "name", "D": "phone"}
    assert shown() == ("1", picked)
    assert shown() == ("1", picked)  # 읽는 동안은 새로고침해도 남는다
    read(admin, values=[*HEAD, "주소"], row=2)  # 도우미가 번호를 바꿔 읽었다
    with with_tenant(admin.tenant):
        Job.objects.update(status=Job.Status.DONE)
    assert shown() == ("2", picked)  # 고치지 않은 번호는 새로 읽은 것
    assert shown() == ("2", picked)  # 읽기가 끝난 뒤 새로고침해도 남는다(#341)

    assert post(admin, col_0_C="", col_0_D="phone", row_0="2").status_code == 302  # 확인
    assert "ledger_map_draft:alpha" not in admin.client.session


def screen(who: Seat) -> Section:
    shown: Section = who.client.get(who.url(URL)).context["sections"][0]
    return shown


def refresh(who: Seat, shown: Section, **changes: str) -> None:
    """`shown` 화면에서 「새로고침」 — 그 화면의 값에 바꾼 것을 얹어 보낸다."""
    data = {
        "action": "keep",
        "tab_0": shown.header.tab,
        "was_0": shown.binding.kind if shown.binding else "",
        "sig_0": shown.sig,
        "base_0": shown.base,
        "kind_0": shown.kind,
        "row_0": shown.row_number,
        "read_0": shown.row_number,
        "id_0": shown.id_col,
    } | {f"col_0_{r.column}": r.field for r in shown.rows}
    who.client.post(who.url(URL), data | changes)


def picked(shown: Section) -> tuple[str, str, dict[str, str]]:
    return shown.kind, shown.id_col, {r.column: r.field for r in shown.rows if r.field}


def arrive(fake: FakeProvider) -> None:
    with llm_provider.override({"fake": fake}):
        worker.run_once("test")


def test_an_answer_that_arrived_before_the_refresh_is_shown() -> None:
    """종류만 고르고 새로고침해도, 그새 온 제안의 코드 열·칸이 빈 값에 덮이지 않는다(#344 가)."""
    admin = seat("alpha", role="admin")
    read(admin)
    waiting = screen(admin)
    arrive(answer(("B", "name"), ("C", "phone")))
    refresh(admin, waiting, kind_0="customers")
    assert picked(screen(admin)) == ("customers", "A", {"B": "name", "C": "phone"})


def test_an_answer_for_a_new_column_is_shown_after_a_refresh() -> None:
    """맞춘 장부의 새 열 — 아무것도 고르지 않고 새로고침해도 제안이 보인다(#344 나)."""
    admin = seat("alpha", role="admin")
    bind(admin.tenant, {"customers": SheetMap(tab="거래처", id_col="A", columns={"name": "B"})})
    read(admin)
    waiting = screen(admin)
    arrive(answer(("B", "name"), ("C", "phone")))
    refresh(admin, waiting)
    assert picked(screen(admin)) == ("customers", "A", {"B": "name", "C": "phone"})


def test_a_suggestion_the_admin_cleared_stays_cleared() -> None:
    admin = seat("alpha", role="admin")
    read(admin)
    suggest(admin, answer(("B", "name"), ("C", "phone")))
    refresh(admin, screen(admin), col_0_C="")
    for _ in range(2):  # 되살아난 화면에서 다시 눌러도 남는다
        shown = screen(admin)
        assert picked(shown) == ("customers", "A", {"B": "name"})
        refresh(admin, shown)


def test_keep_from_a_screen_older_than_the_read_does_not_move_picks() -> None:
    admin = seat("alpha", role="admin")
    read(admin)
    post(admin, action="reread", read_0="1", col_0_C="", col_0_D="phone")
    sig = admin.client.get(admin.url(URL)).context["sections"][0].sig
    read(admin, values=["거래처코드", "구분", "상호", "전화번호", "메모"])  # 열이 하나 밀렸다
    with with_tenant(admin.tenant):
        Job.objects.update(status=Job.Status.DONE)
    kept = form(was_0="", sig_0=sig, col_0_C="", col_0_D="phone", action="keep")
    admin.client.post(admin.url(URL), kept)  # 옛 화면을 본 스크립트가 보낸다
    section = admin.client.get(admin.url(URL)).context["sections"][0]
    assert {r.column: r.field for r in section.rows if r.field} == {}


def test_kept_picks_are_dropped_when_the_mapping_version_changes() -> None:
    admin = seat("alpha", role="admin")
    read(admin)
    post(admin, action="keep", col_0_C="", col_0_D="phone")
    bind(admin.tenant, {"customers": SheetMap(tab="거래처", id_col="A", columns={"name": "B"})})
    section = admin.client.get(admin.url(URL)).context["sections"][0]
    assert {r.column: r.field for r in section.rows if r.field} == {"B": "name"}
    assert "ledger_map_draft:alpha" not in admin.client.session


def test_a_refresh_before_the_ai_answer_does_not_blank_it() -> None:
    admin = seat("alpha", role="admin")
    read(admin)
    post(admin, action="keep", kind_0="", id_0="", col_0_B="", col_0_C="")
    suggest(admin, answer(("B", "name")))
    section = admin.client.get(admin.url(URL)).context["sections"][0]
    assert {r.column: r.field for r in section.rows if r.field} == {"B": "name"}


def test_an_old_session_draft_without_heads_still_shows_the_page() -> None:
    admin = seat("alpha", role="admin")
    read(admin)
    post(admin, action="reread", read_0="1", col_0_C="", col_0_D="phone")
    session = admin.client.session
    key = "ledger_map_draft:alpha"
    session[key] = {k: v for k, v in session[key].items() if k != "heads"}
    session.save()
    assert admin.client.get(admin.url(URL)).status_code == 200
    assert post(admin, action="reread", read_0="1", col_0_D="phone").status_code in (200, 302, 303)


def test_picks_on_shifted_columns_are_not_put_on_other_headers() -> None:
    """다시 읽어 열이 밀리면 고르던 값이 다른 머리에 붙지 않는다(#227-14)."""
    admin = seat("alpha", role="admin")
    read(admin)
    post(admin, action="reread", read_0="1", col_0_C="", col_0_D="phone")
    read(admin, values=["거래처코드", "구분", "상호", "전화번호", "메모"])  # 열이 하나 밀렸다
    with with_tenant(admin.tenant):
        Job.objects.update(status=Job.Status.DONE)
    section = admin.client.get(admin.url(URL)).context["sections"][0]
    assert {r.column: r.field for r in section.rows if r.field} == {}


def test_a_column_without_a_header_shows_its_letter_once() -> None:
    admin = seat("alpha", role="admin")
    bind(admin.tenant, {"customers": SheetMap(tab="거래처", id_col="A", columns={"name": "B"})})
    read(admin, values=["코드", "", "전화"])
    page = admin.client.get(admin.url(URL)).content.decode()
    assert "B열 B열" not in page and ">B열</option>" in page


def test_a_reread_with_the_same_header_does_not_bring_the_candidates_back() -> None:
    """관리자가 맞추지 않기로 한 탭은 머리 줄이 그대로면 다시 읽어도 AI 에 묻지 않는다(#227-5)."""
    admin = seat("alpha", role="admin")
    read(admin)
    fake = answer(("B", "name"))
    suggest(admin, fake)
    admin.client.get(admin.url(URL))
    with with_tenant(admin.tenant):
        SheetBinding.objects.all().delete()
        ColumnMap.objects.all().delete()  # 관리자가 이 탭은 맞추지 않기로 하고 확인했다
    read(admin)  # 같은 머리 줄을 다시 읽음 — 읽은 시각만 바뀐다
    suggest(admin, fake)
    assert len(fake.requests) == 1


def test_wrong_row_number_is_shown_after_the_redirect() -> None:
    admin = seat("alpha", role="admin")
    read(admin)
    assert post(admin, action="reread", row_0="11").status_code == 302
    page = admin.client.get(admin.url(URL))
    assert "머리 줄 번호는 1~10입니다" in page.content.decode()
    assert page.context["sections"][0].row_number == "1"  # 잘못 친 번호는 두지 않는다(#227-15)
    assert admin.client.get(admin.url(URL)).context["sections"][0].row_number == "1"
    with with_tenant(admin.tenant):
        assert not Job.objects.exists()


def test_failed_read_is_shown() -> None:
    admin = seat("alpha", role="admin")
    with with_tenant(admin.tenant):
        Job.objects.create(
            kind=Job.Kind.HEADER, status=Job.Status.FAILED, result={"error": "파일이 없습니다"}
        )
    page = admin.client.get(admin.url(URL)).content.decode()
    assert "머리 줄을 읽지 못했습니다" in page
    assert "파일이 없습니다" in page


def test_only_admins_and_only_their_tenant(two_tenants: tuple[Seat, Seat]) -> None:
    alpha, beta = two_tenants
    read(alpha)
    staff = seat("alpha", role="staff")
    assert staff.client.get(staff.url(URL)).status_code == 403
    assert staff.client.post(staff.url(URL), {"action": "reread"}).status_code == 403
    assert_closed(beta, alpha, [URL])
    assert "상호" not in beta.client.get(beta.url(URL)).content.decode()


def test_confirmed_map_is_shown_before_any_header_is_read() -> None:
    """옮겨 온 맞춤은 머리 줄을 읽지 않아도 보이고, 읽으면 고르는 표로 바뀐다(#232)."""
    admin = seat("alpha", role="admin")
    bind(admin.tenant, {"customers": SheetMap(tab="거래처", id_col="A", columns={"name": "B"})})
    page = admin.client.get(admin.url(URL)).content.decode()
    table = page[page.index('aria-label="거래처 칸"') :].split("</ul>")[0]
    assert all(text in table for text in ("B열", "이름", "이전 설정에서 옮김"))
    assert "머리 줄을 읽기 전이라 바꿀 수 없습니다" in page  # 읽기 전용인 까닭(#254-7)
    assert "B열 B열" not in page  # 머리 글이 없는 열은 열 글자만(#227-11)
    assert "읽은 머리 줄이 없습니다." not in page
    assert 'value="confirm"' not in page
    with with_tenant(admin.tenant):
        Helper.objects.create(client_id="helper", seen_at=now())
    assert 'value="reread"' in admin.client.get(admin.url(URL)).content.decode()

    read(admin)
    page = admin.client.get(admin.url(URL)).content.decode()
    assert page.count('aria-label="거래처 칸"') == 1
    assert 'aria-label="상호 앱 칸"' in page and 'value="confirm"' in page


def extra_columns() -> dict[str, tuple[str, str]]:
    """확인된 거래처 맞춤의 열 → (앱 칸, 역할)."""
    maps = ColumnMap.objects.filter(kind="customers").exclude(model_field="")
    return {m.column: (m.model_field, m.role) for m in maps}


def test_extra_column_takes_the_header_as_its_name() -> None:
    admin = seat("alpha", role="admin")
    read(admin, values=["거래처코드", "상호", " 마을 ", "메모"])

    assert post(admin, col_0_C="extra", col_0_D="").status_code == 302
    with with_tenant(admin.tenant):
        assert do_map()["sheets"]["customers"]["columns"] == {"name": "B", "extra:마을": "C"}
        assert mapping.version() == 1
        assert mapping.customer_roles() == {}


def test_changing_only_the_role_keeps_the_version() -> None:
    admin = seat("alpha", role="admin")
    read(admin)
    assert post(admin, col_0_C="extra", col_0_D="extra").status_code == 302

    assert post(admin, col_0_C="extra", col_0_D="extra", role_0_D="twin").status_code == 302
    with with_tenant(admin.tenant):
        assert mapping.version() == 1
        assert mapping.customer_roles() == {"twin": "메모"}
    page = admin.client.get(admin.url(URL))
    rows = page.context["sections"][0].rows
    assert [(r.field, r.role) for r in rows[2:]] == [("extra", ""), ("extra", "twin")]


def test_version_hint_and_notice_follow_what_is_real() -> None:
    admin = seat("alpha", role="admin")
    read(admin)
    assert post(admin, col_0_C="extra", col_0_D="extra").status_code == 302
    page = admin.client.get(admin.url(URL))
    # 확인된 것과 같게 읽으면 확인해도 판이 그대로다
    assert page.context["next_version"] == page.context["this_version"] == 1
    assert post(admin, col_0_C="extra", col_0_D="extra", role_0_D="twin").status_code == 302
    assert "판 1 그대로 확인됨 · 역할 저장됨" in admin.client.get(admin.url(URL)).content.decode()
    # 칸을 바꾸면 다음 판
    with with_tenant(admin.tenant):
        moved = mapping.Choice("거래처", "customers", 1, "A", (mapping.Column("B", "", "name"),))
        assert mapping.next_version([moved], {"거래처"}) == 2


def test_saved_view_shows_the_role_label_only_on_rows_with_a_role() -> None:
    admin = seat("alpha", role="admin")
    bind(
        admin.tenant,
        {"customers": SheetMap(tab="거래처", id_col="A", columns={"name": "B", "village": "C"})},
    )
    page = admin.client.get(admin.url(URL)).content.decode()
    table = page[page.index('aria-label="거래처 칸"') :].split("</ul>")[0]
    assert '<span class="sc-field-label">역할</span>' not in table
    with with_tenant(admin.tenant):
        ColumnMap.objects.filter(column="C").update(role="twin")
    page = admin.client.get(admin.url(URL)).content.decode()
    table = page[page.index('aria-label="거래처 칸"') :].split("</ul>")[0]
    assert table.count('<span class="sc-field-label">역할</span>') == 1


def test_confirmed_extra_column_keeps_its_name_until_unmapped() -> None:
    admin = seat("alpha", role="admin")
    read(admin)
    assert post(admin, col_0_C="", col_0_D="extra").status_code == 302
    with with_tenant(admin.tenant):
        ColumnMap.objects.filter(column="D").update(migrated_from="village")
    read(admin, values=[*HEAD[:3], "마을명"])

    assert post(admin, col_0_C="", col_0_D="extra", role_0_D="owner").status_code == 302
    with with_tenant(admin.tenant):
        assert extra_columns()["D"] == ("extra:메모", "owner")
        assert ColumnMap.objects.get(column="D").migrated_from == "village"
        assert mapping.version() == 1

    assert post(admin, col_0_C="", col_0_D="").status_code == 302
    assert post(admin, col_0_C="", col_0_D="extra").status_code == 302
    with with_tenant(admin.tenant):
        assert extra_columns()["D"] == ("extra:마을명", "")
        assert ColumnMap.objects.get(column="D").migrated_from == ""
        assert mapping.version() == 3


def test_dropping_a_confirmed_sheet_raises_the_version() -> None:
    admin = seat("alpha", role="admin")
    bind(admin.tenant, {"customers": SheetMap(tab="거래처", id_col="A", columns={"name": "B"})})
    bind(admin.tenant, {"products": SheetMap(tab="품목", id_col="A", columns={"name": "B"})})
    with with_tenant(admin.tenant):
        before = mapping.version()
        user = admin.user
        choice = mapping.Choice("거래처", "customers", 1, "A", (mapping.Column("B", "", "name"),))
        assert mapping.confirm([choice], {"거래처"}, user) == before
        assert mapping.confirm([choice], {"거래처", "품목"}, user) == before + 1


@pytest.mark.parametrize(
    ("head", "changes", "message", "focus"),
    [
        (
            ["거래처코드", "상호", "마을", " 마을 "],
            {"col_0_C": "extra", "col_0_D": "extra"},
            "추가 칸 이름 「마을」이 둘입니다",
            ("C", "field"),
        ),
        (
            ["거래처코드", "상호", "가" * 59, "메모"],
            {"col_0_C": "extra"},
            "추가 칸 이름은 58자까지입니다",
            ("C", "field"),
        ),
        (
            HEAD,
            {"col_0_C": "extra", "col_0_D": "extra", "role_0_C": "twin", "role_0_D": "twin"},
            "동명 구분은 한 칸만 고를 수 있습니다",
            ("D", "role"),
        ),
        (
            HEAD,
            {"col_0_C": "extra", "col_0_D": "extra", "role_0_C": "owner", "role_0_D": "owner"},
            "넘길 담당자는 한 칸만 고를 수 있습니다",
            ("D", "role"),
        ),
        (HEAD, {"role_0_C": "twin"}, "역할은 추가 칸에만 고를 수 있습니다", ("C", "role")),
        (
            HEAD,
            {"col_0_C": "extra", "role_0_C": "boss"},
            "역할은 추가 칸에만 고를 수 있습니다",
            ("C", "role"),
        ),
    ],
)
def test_confirm_refuses_bad_extra_columns(
    head: list[str], changes: dict[str, str], message: str, focus: tuple[str, str]
) -> None:
    admin = seat("alpha", role="admin")
    read(admin, values=head)
    response = post(admin, **changes)
    assert response.status_code == 200
    assert any(message in e for e in response.context["errors"])
    rows = response.context["sections"][0].rows
    assert [(r.column, r.focus) for r in rows if r.focus] == [focus]
    html = response.content.decode()
    assert 'aria-describedby="lm-errors"' in html
    assert html.count(" data-focus") == 1
    with with_tenant(admin.tenant):
        assert not SheetBinding.objects.filter(version__gt=0).exists()


def test_a_name_of_58_letters_is_accepted() -> None:
    admin = seat("alpha", role="admin")
    read(admin, values=["거래처코드", "상호", "가" * 58, "메모"])
    assert post(admin, col_0_C="extra").status_code == 302
    with with_tenant(admin.tenant):
        assert extra_columns()["C"] == ("extra:" + "가" * 58, "")


def test_only_the_customer_sheet_takes_extra_columns() -> None:
    admin = seat("alpha", role="admin")
    read(admin)
    response = post(admin, kind_0="products", col_0_C="unit", col_0_D="extra")
    assert response.status_code == 302
    with with_tenant(admin.tenant):
        assert mapping.sheets()["products"]["columns"] == {"name": "B", "unit": "C"}


def test_saved_view_shows_extra_columns_and_roles() -> None:
    admin = seat("alpha", role="admin")
    bind(
        admin.tenant,
        {"customers": SheetMap(tab="거래처", id_col="A", columns={"name": "B", "village": "C"})},
    )
    with with_tenant(admin.tenant):
        ColumnMap.objects.filter(column="C").update(role="twin")
    page = admin.client.get(admin.url(URL)).content.decode()
    table = page[page.index('aria-label="거래처 칸"') :].split("</ul>")[0]
    assert "추가 칸 · 마을" in table
    assert "동명 구분" in table


def answer_sheets(*sheets: dict[str, JSON]) -> FakeProvider:
    data: dict[str, JSON] = {"sheets": list(sheets)}
    return FakeProvider().script(
        LlmResponse(text=json.dumps(data), usage=Usage(input=40, output=10), model="m", json=data)
    )


def sheet(tab: str, kind: str, id_column: str, *columns: tuple[str, str]) -> dict[str, JSON]:
    cells: list[JSON] = [{"column": c, "field": f} for c, f in columns]
    return {"tab": tab, "kind": kind, "id_column": id_column, "columns": cells}


BOTH = {"B": "name", "C": "phone"}


@pytest.mark.parametrize(
    ("head", "said", "id_col", "stored"),
    [
        # 머리 글로 답해도 그 탭에서 하나로 정해지면 담긴다 — 공백·대소문자는 가리지 않는다(#402)
        (["거래처 코드", "상호", "Tel No"], ("거래처코드", "상호", "telno"), "A", BOTH),
        # 같은 머리 글이 둘이면 버린다
        (["코드", "상호", "상호"], ("코드", "상호", "없는 머리"), "A", {}),
        # 열 글자가 머리 글보다 먼저다
        (["B", "C", "A"], ("A", "B", "C"), "A", BOTH),
        # 같은 열을 열 글자와 머리 글로 함께 답하면 열 글자가 이긴다
        (["코드", "상호", "전화"], ("A", "B", "상호"), "A", {"B": "name"}),
    ],
)
def test_an_answer_by_header_text(
    head: list[str], said: tuple[str, str, str], id_col: str, stored: dict[str, str]
) -> None:
    admin = seat("alpha", role="admin")
    read(admin, values=head)
    code, name, phone = said
    fake = answer_sheets(sheet("거래처", "customers", code, (name, "name"), (phone, "phone")))
    suggest(admin, fake)
    with with_tenant(admin.tenant):
        assert SheetBinding.objects.get().id_col == id_col
        assert dict(ColumnMap.objects.values_list("column", "model_field")) == stored
    assert "열 글자" in fake.requests[0].system


def test_a_tab_without_a_stored_suggestion_says_so() -> None:
    admin = seat("alpha", role="admin")
    read(admin)
    read(admin, tab="메모장", values=["제목", "내용"])
    suggest(admin, answer_sheets(sheet("거래처", "customers", "A", ("B", "name"))))
    said = "AI 칸 제안 없음 · 메모장</p>"
    assert said in admin.client.get(admin.url(URL)).content.decode()
    memo = admin.client.get(admin.url(URL)).context["sections"][1]
    assert post(admin, tab_1="메모장", kind_1="", sig_1=memo.sig).status_code == 302  # 확인
    assert "AI 칸 제안 없음" not in admin.client.get(admin.url(URL)).content.decode()


def test_the_state_tells_whether_a_suggestion_is_still_being_found() -> None:
    admin = seat("alpha", role="admin")
    read(admin)

    def state() -> object:
        accept = {"accept": "application/json"}
        return admin.client.get(admin.url(URL), headers=accept).json()["ai"]

    screen(admin)
    assert state() is True
    arrive(answer(("B", "name")))
    assert state() is False


def test_a_cell_changed_before_the_answer_stays() -> None:
    admin = seat("alpha", role="admin")
    read(admin)
    waiting = screen(admin)
    refresh(admin, waiting, kind_0="customers", col_0_D="address")
    arrive(answer(("B", "name"), ("C", "phone"), ("D", "phone")))
    assert picked(screen(admin)) == ("customers", "A", {"B": "name", "C": "phone", "D": "address"})


def test_a_cleared_suggestion_stays_cleared_when_another_answer_arrives() -> None:
    admin = seat("alpha", role="admin")
    read(admin)
    suggest(admin, answer(("B", "name"), ("C", "phone")))
    read(admin, tab="메모장", values=["제목", "내용"])
    waiting = screen(admin)
    refresh(admin, waiting, col_0_C="")
    arrive(answer_sheets(sheet("메모장", "products", "A", ("B", "name"))))
    assert picked(screen(admin)) == ("customers", "A", {"B": "name"})


def test_cut_between_proposals_and_ledger_keeps_neither(monkeypatch: pytest.MonkeyPatch) -> None:
    """제안이 담긴 탭은 다시 묻지 않는다 — 원장 줄(비용) 없이 제안만 남지 않는다."""

    def cut(**_: object) -> None:
        raise shutdown.Interrupted

    who = seat("alpha", role="admin")
    read(who)
    with monkeypatch.context() as patch, pytest.raises(shutdown.Interrupted):
        patch.setattr(LedgerEntry.objects, "create", cut)
        suggest(who, answer(("B", "name")))
    shutdown.reset()
    with llm_provider.override({"fake": answer(("B", "name"))}):
        worker.run_once("test")
    with with_tenant(who.tenant):
        assert LedgerEntry.objects.filter(action=LedgerEntry.Action.AI_SUGGESTED).count() == 1
        assert ColumnMap.objects.filter(column="B", model_field="name").count() == 1
