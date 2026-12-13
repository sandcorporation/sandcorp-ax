"""「쓰기 상태」의 거래처 갈래: 보는 권한, 줄의 상태와 단추, 다시 보내기·직접 넣음·버리기."""

from __future__ import annotations

import re

import pytest
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Membership

from accounts.testing import Seat, seat
from axhelper.excel import SheetMap
from connector import api
from connector.models import Write
from connector.testing import bind
from intake.models import Message
from orders.tests.test_customers import (
    _confirm,
    _fresh,
    _load,
    _proposal,
    _state,
    _step,
    _two,
    _writes,
)
from orders.tests.test_ledger_writes import (
    NEW_ROW,
    _copy,
    _customer_jobs,
    _drafted,
    _now_at,
    _ready,
    _report,
)
from proposals.models import CustomerProposal
from proposals.transitions import EXISTS

pytestmark = pytest.mark.usefixtures("recorded_drafts")

PATH = "writes/customers/"
FAILED = {"error": "저장 실패: 디스크"}


def _screen(who: Seat, query: str = "") -> str:
    response = who.client.get(who.url(PATH + query))
    assert response.status_code == 200
    return response.content.decode()


def _press(who: Seat, action: str, code: str = ""):  # type: ignore[no-untyped-def]
    data = {"action": action, "proposal": _proposal(who).pk, "code": code}
    return who.client.post(who.url(PATH), data)


def _rows(page: str) -> list[str]:
    """줄 이름들."""
    return re.findall(r'<article aria-label="([^"]*)"', page)


def _buttons(page: str) -> list[str]:
    """줄 단추 이름에서 거래처를 뗀 것."""
    return re.findall(r'aria-label="들녘농원 (?!거래처 쓰기|장부에 적을 칸)([^"]*)"', page)


def _stopped(who: Seat, result: dict[str, object] | None = None) -> tuple[Message, Message]:
    first, second = _drafted(who)
    assert _step(who, first, "write", **NEW_ROW).status_code == 303
    _report(who, "failed", result or FAILED)
    return first, second


def test_only_people_who_may_write_the_customer_ledger_see_it(db: None) -> None:
    owner, staff = seat("alpha"), seat("alpha", role="staff")
    _ready(owner)
    assert staff.client.get(staff.url(PATH)).status_code == 403
    assert staff.client.post(staff.url(PATH), {"action": "discard"}).status_code == 403
    assert PATH not in staff.client.get(staff.url("writes/")).content.decode()
    assert f"/t/alpha/{PATH}" in owner.client.get(owner.url("writes/")).content.decode()

    with with_tenant(owner.tenant):
        membership = Membership.objects.get(tenant=owner.tenant, user=staff.user)
    owner.client.post(owner.url("members/roles/"), {"membership": membership.pk, "allowed": "1"})
    assert "거래처 쓰기가 없습니다" in _screen(staff)


def test_failed_write_shows_why_and_is_sent_again(two_tenants: tuple[Seat, Seat]) -> None:
    a, b = two_tenants
    _stopped(a)

    page = _screen(a)
    assert _rows(page) == ["들녘농원 거래처 쓰기, 멈춤: 저장 실패: 디스크"]
    assert _buttons(page) == ["다시 보내기", "직접 넣음", "버리기"]
    assert "묶인 주문 2 · 보류 1 · 확인 전 1" in page
    assert _rows(_screen(b)) == []  # 다른 테넌트
    other = b.client.post(b.url(PATH), {"action": "discard", "proposal": _proposal(a).pk})
    assert other.status_code == 404

    assert _press(a, "resend").status_code == 303
    assert len(_customer_jobs(a)) == 2
    page = _screen(a)
    assert _rows(page) == ["들녘농원 거래처 쓰기, 쓰는 중"]
    assert "일감 대기" in page and "묶인 주문 2 · 거래처 대기 1 · 확인 전 1" in page


def test_existing_code_is_entered_by_hand_not_resent(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    first, _second = _stopped(a, {"exists": True})
    assert _now_at(a) == ("stopped", EXISTS)

    page = _screen(a)
    assert _rows(page) == ["들녘농원 거래처 쓰기, 멈춤: 장부에 이미 있는 코드"]
    assert _buttons(page) == ["직접 넣음", "버리기"]
    assert "「직접 넣음」에 코드를 적으세요" in page
    refused = _press(a, "resend")
    assert refused.status_code == 409 and "직접 넣음" in refused.content.decode()
    assert len(_customer_jobs(a)) == 1

    empty = _press(a, "manual")
    assert empty.status_code == 400 and 'aria-invalid="true"' in empty.content.decode()
    _copy(a, "C100")
    assert _press(a, "manual", "C100").status_code == 303
    assert _now_at(a) == ("applied", "") and _writes(a, first) == 1
    page = _screen(a)
    assert _rows(page) == ["들녘농원 거래처 쓰기, 반영됨"]
    assert _buttons(page) == [] and "묶인 주문 2 · 나감 1 · 확인 전 1" in page


def test_unconfirmed_orders_are_not_shown_as_sent_once_the_customer_is_in(
    two_tenants: tuple[Seat, Seat],
) -> None:
    """거래처가 반영돼도 확인 전 주문은 장부에 안 갔다(#234)."""
    a, _ = two_tenants
    _ready(a)
    first, _second = _two(a)
    _step(a, first, "new")
    _step(a, first, "write", **NEW_ROW)
    assert "묶인 주문 2 · 확인 전</summary>" in _screen(a)

    _report(a, "done")
    _copy(a, "C100")
    page = _screen(a)
    assert _rows(page) == ["들녘농원 거래처 쓰기, 반영됨"]
    assert "오늘 반영됨</dt>" in page and 'title="끝나지 않은 쓰기 0"' in page
    assert "묶인 주문 2 · 확인 전</summary>" in page and "나감" not in page

    assert _confirm(a, _fresh(a, first)).status_code == 303
    page = _screen(a)
    assert "묶인 주문 2 · 나감 1 · 확인 전 1" in page
    assert ">나감</span>" in page and ">확인 전</span>" in page  # 펼치면 건마다 상태
    with with_tenant(a.tenant):
        Write.objects.filter(message=first).update(status=Write.Status.DONE)
    assert "완료 1" in _screen(a)


def test_waiting_code_can_be_fixed(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    first, _second = _drafted(a)
    _step(a, first, "write", **NEW_ROW)
    _report(a, "done")
    page = _screen(a)
    assert _rows(page) == ["들녘농원 거래처 쓰기, 사본 대기"]
    assert _buttons(page) == ["코드 고치기", "버리기"] and "시한 " in page
    assert (
        'title="엑셀에 쓴 줄이 다음 장부 읽기에 보이기를 기다리는 중"' in page
    )  # 뜻 풀이(#227-35)

    with with_tenant(a.tenant):  # 다른 열린 제안이 C200 을 기다린다
        CustomerProposal.objects.create(name_key="다른손님", state="draft", waiting_code="C200")
        mine = CustomerProposal.objects.get(state="awaiting_copy").pk
    data = {"action": "fix", "proposal": mine, "code": "C200"}
    taken = a.client.post(a.url("writes/customers/"), data)
    assert taken.status_code == 409 and "코드 C200은 이미 있습니다" in taken.content.decode()
    assert a.client.post(a.url("writes/customers/"), data | {"code": "C101"}).status_code == 303
    with with_tenant(a.tenant):
        assert CustomerProposal.objects.get(pk=mine).waiting_code == "C101"


def test_discard_asks_first_and_drops_the_orders(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    first, second = _stopped(a)

    asked = _screen(a, f"?act=discard&p={_proposal(a).pk}")
    assert 'role="alertdialog"' in asked
    assert "버리면 묶인 주문 2건도 버립니다. 되돌릴 수 없습니다." in asked
    assert _now_at(a)[0] == "stopped"

    assert _press(a, "discard").status_code == 303
    assert _now_at(a)[0] == "discarded"
    assert _state(a, first) == "skipped" and _state(a, second) == "skipped"
    page = _screen(a)
    assert "들녘농원 버림 · 묶인 주문 2건 버림" in page and _rows(page) == []


def test_cannot_discard_while_the_helper_is_writing(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    first, _second = _drafted(a)
    _step(a, first, "write", **NEW_ROW)
    with with_tenant(a.tenant):
        [job] = api.do_claim({})["jobs"]
        api.do_begin(job["id"], {"attempt": job["attempt"]})

    page = _screen(a)
    assert "끝나기 전에는 버릴 수 없음" in page
    assert re.search(r'<button[^>]* disabled aria-label="들녘농원 버리기"', page)
    assert _press(a, "discard").status_code == 409
    assert _now_at(a)[0] == "writing"


def test_draft_stays_reachable_after_every_order_is_confirmed(
    two_tenants: tuple[Seat, Seat],
) -> None:
    """확인함에는 확인한 건이 없다 — 초안은 여기서 쓰거나 기다린다."""
    a, _ = two_tenants
    _ready(a)
    _copy(a)  # 다음 코드를 제안할 사본
    first, second = _two(a)
    _step(a, first, "new")
    assert _confirm(a, first).status_code == 303 and _confirm(a, second).status_code == 303

    page = _screen(a)
    assert _rows(page) == ["들녘농원 거래처 쓰기, 초안"]
    assert _buttons(page) == ["장부에 쓰기", "등록 뒤 다시 맞추기", "버리기"]
    code = _proposal(a).draft["code"]
    assert code == "C008"
    assert f'value="{code}"' in _screen(a, f"?act=write&p={_proposal(a).pk}")
    assert _press(a, "write", code).status_code == 303
    assert _now_at(a) == ("writing", "") and len(_customer_jobs(a)) == 1


def test_waiting_customer_shows_what_to_write_in_the_ledger(
    two_tenants: tuple[Seat, Seat],
) -> None:
    """사람이 엑셀에 옮겨 적을 이름·전화·주소가 카드와 거래처 줄에 남는다(#230)."""
    a, _ = two_tenants
    first, _second = _drafted(a)
    assert _step(a, first, "later", **NEW_ROW, address="새길 12").status_code == 303
    guide = "엑셀 거래처 탭에 코드 C100 로 적으면 맞춥니다"
    for page in (_screen(a),):  # 확인한 건의 주소는 건 읽기로 간다(카드 칸은 열린 건만)
        entry = page[page.index('aria-label="들녘농원 장부에 적을 칸"') :].split("</dl>")[0]
        assert all(value in entry for value in ("들녘농원", "010-0000-9999", "새길 12"))
        assert guide in page

    with with_tenant(a.tenant):  # 보관 기한이 지나 전화·주소가 비워졌다
        CustomerProposal.objects.update(draft={"name": "들녘농원", "code": "C100"})
    for page in (_screen(a),):  # 확인한 건의 주소는 건 읽기로 간다(카드 칸은 열린 건만)
        entry = page[page.index('aria-label="들녘농원 장부에 적을 칸"') :].split("</dl>")[0]
        assert "<dt>전화</dt><dd>—</dd><dt>주소</dt><dd>—</dd>" in entry


def test_ledger_entry_leaves_out_columns_the_ledger_lacks(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    _load(a)
    bind(a.tenant, {"customers": SheetMap(tab="거래처", id_col="A", columns={"name": "B"})})
    first, _second = _two(a)
    assert _step(a, first, "new").status_code == 303
    assert _step(a, first, "later", name="들녘농원", code="C100").status_code == 303
    for page in (_screen(a),):  # 확인한 건의 주소는 건 읽기로 간다(카드 칸은 열린 건만)
        entry = page[page.index('aria-label="들녘농원 장부에 적을 칸"') :].split("</dl>")[0]
        assert "<dt>이름</dt>" in entry and "<dt>전화</dt>" not in entry
        assert "<dt>주소</dt>" not in entry
        assert 'role="group" aria-label="들녘농원 장부에 적을 칸"' in page


def test_every_write_status_has_a_word_for_the_bound_orders() -> None:
    from orders.customer_writes_page import SENT

    assert set(SENT) == set(Write.Status)
