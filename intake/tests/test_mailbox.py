"""관리자 「메일 연결」 화면과 업무 칸의 연결·폴더·필터(#103). 연결은 가짜 경계 뒤."""

from __future__ import annotations

from collections.abc import Generator
from datetime import UTC, datetime

import pytest
from sandcorp_kit.core.context import with_tenant

from accounts.testing import Seat, seat
from intake import mailbox_link, mailbox_page
from intake.mailbox_link import Outcome
from intake.models import FlowDef, FlowSettings
from intake.tests.mailbox_fake import FakeMailbox, gmail, outlook
from mailgate.models import FilteredMail

PAGE = "settings/mailbox/"
FLOW = "settings/flow/"
AUTH = "https://login.example.test/authorize?p=microsoft"
BACK = f"/t/alpha/{PAGE}"


@pytest.fixture
def box() -> Generator[FakeMailbox]:
    fake = FakeMailbox()
    old = mailbox_link.use(fake)
    yield fake
    mailbox_link.use(old)


@pytest.fixture
def admin(db: None) -> Seat:
    return seat("alpha", role="admin")


def _mail_flow(who: Seat, key: str = "ask", name: str = "문의 응대", **kw: object) -> None:
    with with_tenant(who.tenant):
        FlowDef.objects.create(
            key=key, name=name, source="mail", target="mail_reply",
            inlets=["forward", "mailbox"], outlets=["ours", "customer"],
        )  # fmt: skip
        s = FlowSettings(flow=key, enabled=True, mail_route="forward", reply_route="ours")
        for k, v in kw.items():
            setattr(s, k, v)
        s.save()


def _settings(who: Seat, key: str = "ask") -> FlowSettings:
    with with_tenant(who.tenant):
        return FlowSettings.current(key)


def test_only_flow_manage_opens_and_other_tenant_hidden(admin: Seat, box: FakeMailbox) -> None:
    box.add("alpha", outlook())
    box.add("beta", outlook("b1", "help@beta.example.com"))
    staff = seat("alpha", role="staff")
    assert staff.client.get(staff.url(PAGE)).status_code == 403
    r = staff.client.post(staff.url(PAGE), {"action": "disconnect", "id": "c1"})
    assert r.status_code == 403
    assert box.disconnected == []
    assert "메일 연결" not in staff.client.get(staff.url()).content.decode()

    body = admin.client.get(admin.url(PAGE)).content.decode()
    assert '<h1 class="sc-page-head-title">메일 연결</h1>' in body
    assert f'href="/t/alpha/{PAGE}" title="메일 연결" aria-current="page"' in body
    assert "help@hanbit.example.com" in body
    assert "help@beta.example.com" not in body
    for action in ("disconnect", "reconnect", "read"):
        r = admin.client.post(admin.url(PAGE), {"action": action, "id": "b1"})
        assert r.status_code == 404
    assert box.disconnected == []


def test_not_connected_offers_both_providers(admin: Seat, box: FakeMailbox) -> None:
    body = admin.client.get(admin.url(PAGE)).content.decode()
    assert "연결된 메일 계정이 없습니다" in body
    assert ">Outlook 연결</button>" in body and ">Gmail 연결</button>" in body
    r = admin.client.post(admin.url(PAGE), {"action": "connect", "provider": "microsoft"})
    assert (r.status_code, r["Location"]) == (303, AUTH)
    assert box.started[-1] == {"provider": "microsoft", "back": BACK, "id": "", "read": False}

    mailbox_link.use(mailbox_link.NotAvailable())
    r = admin.client.post(admin.url(PAGE), {"action": "connect", "provider": "google"})
    assert r.status_code == 303 and r["Location"] == f"/t/alpha/{PAGE}"
    assert mailbox_page.NOT_AVAILABLE in admin.client.get(admin.url(PAGE)).content.decode()


def test_connected_card_shows_scope_by_and_last_receive(admin: Seat, box: FakeMailbox) -> None:
    _mail_flow(admin, mailbox_id="c1", mail_route="mailbox", reply_route="customer")
    box.add("alpha", outlook(), gmail())
    body = admin.client.get(admin.url(PAGE)).content.decode()
    assert body.count('<span class="sc-badge sc-badge--success">연결됨</span>') == 2
    assert "<dt>범위</dt><dd>보내기 · 받기</dd>" in body
    assert "<dt>범위</dt><dd>보내기</dd>" in body
    assert "정하윤" in body and "· 2분마다" in body and "받지 않음" in body
    assert "문의 응대 (받기·보내기)" in body
    assert "다시 연결 필요" not in body
    assert "help@hanbit.example.com 받기 권한 더하기" not in body  # 이미 받기 범위
    assert 'data-open="mb-c1-cut"' in body and "<strong>되돌릴 수 없습니다.</strong>" in body


def test_needs_reconnect_leaver_gap_and_send_only(admin: Seat, box: FakeMailbox) -> None:
    since = datetime(2026, 12, 9, 0, 0, tzinfo=UTC)
    box.add(
        "alpha",
        outlook(state="needs_reconnect", reason="invalid_grant", since=since),
        outlook("c2", "sales@hanbit.example.com", by_active=False, gap_days=8),
        outlook("c3", "order@hanbit.example.com", can_read=False),
    )
    body = admin.client.get(admin.url(PAGE)).content.decode()
    assert '<span class="sc-badge sc-badge--danger">다시 연결 필요</span>' in body
    assert mailbox_page.REASONS["invalid_grant"] in body and " · 멈춤" in body
    assert "연결한 정하윤 님이 비활성입니다" in body
    assert "8일 끊겨 일부 메일을 못 받았을 수 있습니다" in body
    assert body.count(">다시 연결</button>") == 2  # 다시 연결 필요·퇴사
    assert 'aria-label="order@hanbit.example.com 받기 권한 더하기"' in body

    r = admin.client.post(admin.url(PAGE), {"action": "reconnect", "id": "c1"})
    assert r.status_code == 303 and box.started[-1]["id"] == "c1"
    admin.client.post(admin.url(PAGE), {"action": "read", "id": "c3"})
    assert box.started[-1] == {"provider": "microsoft", "back": BACK, "id": "c3", "read": True}


def test_return_from_provider_says_outcome_and_focuses(admin: Seat, box: FakeMailbox) -> None:
    for failure, (title, _) in mailbox_page.FAILURES.items():
        box.next = Outcome("failed", failure=failure)  # type: ignore[arg-type]
        body = admin.client.get(admin.url(PAGE)).content.decode()
        assert f"<strong>{title}</strong>" in body, failure
        assert 'role="alert"' in body
        assert 'id="mb-h" tabindex="-1" data-focus' in body
    assert "이 계정은 연결할 수 없습니다" in mailbox_page.FAILURES["account_taken"][0]
    assert mailbox_page.FAILURES["admin_consent_required"][0] == "회사 관리자 승인이 필요합니다"

    consent = "https://login.example.test/adminconsent?client_id=x"
    box.next = Outcome("failed", failure="admin_consent_required", consent_url=consent)
    body = admin.client.get(admin.url(PAGE)).content.decode()
    assert f'data-copy="{consent}" aria-label="관리자 동의 주소 복사"' in body

    box.next = Outcome("connected", "help@hanbit.example.com")
    body = admin.client.get(admin.url(PAGE)).content.decode()
    assert "<strong>연결됨: help@hanbit.example.com</strong>" in body and 'role="status"' in body
    body = admin.client.get(admin.url(PAGE)).content.decode()
    assert "data-focus" not in body  # 결과는 한 번만


def test_disconnect_turns_flows_off_and_routes_back(admin: Seat, box: FakeMailbox) -> None:
    _mail_flow(admin, mailbox_id="c1", mail_route="mailbox", reply_route="customer",
               mailbox_folder_id="f-ask", mailbox_folder_name="받은 편지함/문의")  # fmt: skip
    box.add("alpha", outlook())
    r = admin.client.post(admin.url(PAGE), {"action": "disconnect", "id": "c1"})
    assert r.status_code == 303 and box.disconnected == ["c1"]
    s = _settings(admin)
    assert (s.enabled, s.mail_route, s.reply_route, s.mailbox_id, s.mailbox_folder_id) == (
        False, "forward", "ours", "", ""
    )  # fmt: skip
    body = admin.client.get(admin.url(PAGE)).content.decode()
    assert "연결을 끊었습니다: help@hanbit.example.com. 문의 응대 업무를 껐습니다." in body
    assert "연결된 메일 계정이 없습니다" in body and "data-focus" in body


def test_flow_panel_blocks_gmail_inlet_and_asks_for_read(admin: Seat, box: FakeMailbox) -> None:
    _mail_flow(admin, mailbox_id="g1")
    box.add("alpha", gmail(), outlook("c3", "order@hanbit.example.com", can_read=False))
    body = admin.client.get(admin.url(FLOW)).content.decode()
    assert '<small class="ax-muted">Gmail 연결은 보내기만 됩니다</small>' in body
    assert "<dt>보낸 계정</dt>" in body

    post = {"action": "mail_save", "flow": "ask", "inquiry": "help@hanbit.example.com",
            "staff": "", "reply_route": "customer"}  # fmt: skip
    r = admin.client.post(admin.url(FLOW), post | {"mail_route": "mailbox", "mailbox": "g1"})
    assert r.status_code == 400
    assert "Gmail 연결은 받는 곳으로 고를 수 없습니다. 보내기만 됩니다." in r.content.decode()
    assert _settings(admin).mail_route == "forward"

    r = admin.client.post(admin.url(FLOW), post | {"mail_route": "mailbox", "mailbox": ""})
    assert "메일 연결을 고르세요." in r.content.decode()

    r = admin.client.post(admin.url(FLOW), post | {"mail_route": "mailbox", "mailbox": "c3"})
    body = r.content.decode()
    assert "받기 권한을 더해야 합니다." in body
    assert 'name="action" value="mailbox_read"' in body

    read = {"action": "mailbox_read", "flow": "ask", "mailbox": "c3"}
    r = admin.client.post(admin.url(FLOW), read)
    assert r.status_code == 303
    assert box.started[-1] == {"provider": "microsoft", "back": f"/t/alpha/{FLOW}?flow=ask",
                               "id": "c3", "read": True}  # fmt: skip
    assert _settings(admin).mailbox_id == "c3"


def test_folder_after_read_focus_taken_and_saved(admin: Seat, box: FakeMailbox) -> None:
    _mail_flow(admin, mailbox_id="c1")
    _mail_flow(admin, "order", "주문 메일", mailbox_id="c1", mail_route="mailbox",
               mailbox_folder_id="f-order", mailbox_folder_name="받은 편지함/주문")  # fmt: skip
    box.add("alpha", outlook())
    with with_tenant(admin.tenant):
        FilteredMail.objects.create(flow="ask", reason="route_changed", sender_hash="a" * 16)

    box.next = Outcome("read_added", "help@hanbit.example.com")
    body = admin.client.get(admin.url(FLOW) + "?flow=ask").content.decode()
    assert "<strong>받기 권한을 더했습니다: help@hanbit.example.com</strong>" in body

    post = {"action": "mail_save", "flow": "ask", "inquiry": "help@hanbit.example.com",
            "staff": "", "reply_route": "customer", "mail_route": "mailbox",
            "mailbox": "c1"}  # fmt: skip
    r = admin.client.post(admin.url(FLOW), post | {"folder": "f-order"})
    assert r.status_code == 400 and "다른 업무가 쓰고 있습니다 (주문 메일)." in r.content.decode()
    assert 'aria-describedby="ml-ask-folder-m" aria-invalid="true"' in r.content.decode()

    r = admin.client.post(admin.url(FLOW), post | {"folder": "f-ask"})
    assert r.status_code == 303
    s = _settings(admin)
    assert (s.mail_route, s.reply_route, s.mailbox_id, s.mailbox_folder_name) == (
        "mailbox", "customer", "c1", "받은 편지함/문의"
    )  # fmt: skip
    assert s.mailbox_inquiry_only is False  # 체크하지 않고 저장

    box.next = Outcome("read_added", "help@hanbit.example.com")
    body = admin.client.get(admin.url(FLOW) + "?flow=ask").content.decode()
    assert 'name="folder" aria-describedby="ml-ask-folder-m" data-focus' in body
    assert '<option value="f-ask" selected>받은 편지함/문의</option>' in body
    assert "옛 전달이 아직 옵니다 1통 (7일)" in body
    assert "받는 곳 바뀜" in body
    assert "help@hanbit.example.com · Outlook" in body  # 보낸 계정
