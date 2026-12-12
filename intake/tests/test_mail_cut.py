"""메일함 연결이 끊긴 동안 관리자 메뉴 점·「끊김」, 관리자 띠, 직원 한 줄(끊긴 연결을 쓰는 업무를 켠
테넌트만, #208) — Slack 알림 멈춤(#165)과 같은 꼴(#198, 명세 #101 「끊김 표시」)."""

from __future__ import annotations

from collections.abc import Generator

import pytest
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.mailbox.models import MailConnection

from accounts.testing import Seat, seat
from intake.models import FlowSettings
from intake.tests.mailbox_kit import CS, HELP, providers, stored

ADMIN_BAND = "메일 연결이 끊겼습니다"
STAFF_LINE = "메일 연결이 끊겨 연결한 메일함으로 받고 보내는 메일이 멈춰 있습니다"
MARK = 'data-mark="mail"'


@pytest.fixture(autouse=True)
def _kit() -> Generator[None]:
    with providers():
        yield


def _page(who: Seat) -> str:
    return who.client.get(who.url()).content.decode()


def _cut(who: Seat) -> MailConnection:
    return stored(who, HELP.mail, status="needs_reconnect", reason="invalid_grant")


def _flow(who: Seat, line: MailConnection, **row: object) -> None:
    """주문 업무(켜짐, 메일 연결 안 씀) 옆에 `line` 을 고른 문의 업무 하나."""
    with with_tenant(who.tenant):
        FlowSettings.objects.create(flow="orders", enabled=True)
        FlowSettings.objects.create(flow="quote", mailbox_id=line.pk, **row)


def test_admin_sees_band_and_menu_mark_until_reconnected(db: None) -> None:
    admin = seat("alpha", role="admin")
    line = _cut(admin)
    page = _page(admin)
    assert ADMIN_BAND in page and STAFF_LINE not in page
    menu = (
        f'<span class="sc-sidenav-label">메일 연결</span>'
        f'<span class="sc-badge sc-badge--warning ax-dot" {MARK}>끊김</span>'
    )
    assert menu in page
    assert f'<a class="ax-link" href="{admin.url("settings/mailbox/")}">메일 연결</a>' in page
    assert '메일 연결<span class="sc-visually-hidden"> 끊김</span></a>' in page  # 좁은 화면 메뉴
    with with_tenant(admin.tenant):
        MailConnection.objects.filter(pk=line.pk).update(status="connected")
    page = _page(admin)
    assert ADMIN_BAND not in page and MARK not in page and "끊김" not in page


@pytest.mark.parametrize(
    ("row", "shown"),
    [
        ({"enabled": False, "mail_route": "mailbox"}, False),  # 문의 응대 꺼짐 · 주문 켜짐
        ({"mail_route": "mailbox"}, True),
        ({"reply_route": "customer"}, True),
        ({"mail_route": "forward", "reply_route": "ours"}, False),  # 연결 id 만 남음
    ],
)
def test_staff_line_only_when_an_enabled_flow_uses_the_cut_connection(
    db: None, row: dict[str, object], shown: bool
) -> None:
    staff = seat("alpha", role="staff")
    _flow(staff, _cut(staff), **row)
    page = _page(staff)
    assert (STAFF_LINE in page) is shown
    assert ADMIN_BAND not in page and MARK not in page and "settings/mailbox/" not in page


def test_staff_line_hidden_when_flows_use_another_connection(db: None) -> None:
    staff = seat("alpha", role="staff")
    _cut(staff)
    _flow(staff, stored(staff, CS.mail), mail_route="mailbox")
    assert STAFF_LINE not in _page(staff)


def test_user_disconnected_and_other_tenant_show_nothing(db: None) -> None:
    admin = seat("alpha", role="admin")
    stored(admin, HELP.mail, status="disconnected")
    other = seat("beta", role="admin")
    _cut(other)
    page = _page(admin)
    assert ADMIN_BAND not in page and MARK not in page
    assert ADMIN_BAND in _page(other)


def test_mailbox_screen_has_no_band_pointing_at_itself(db: None) -> None:
    """메일 연결 화면은 끊김을 카드가 말한다 — 그 화면을 가리키는 띠는 다른 화면에만(#148-36)."""
    admin = seat("alpha", role="admin")
    _cut(admin)
    assert ADMIN_BAND in _page(admin)
    here = admin.client.get(admin.url("settings/mailbox/")).content.decode()
    assert ADMIN_BAND not in here and "다시 연결 필요" in here


def test_staff_line_when_only_waiting_replies_are_left_on_the_cut_line(
    db: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """업무를 우리 발송으로 바꿔도 옛 연결의 대기 답장이 남았으면 직원에게 끊김 줄(#148-44)."""
    staff = seat("alpha", role="staff")
    _flow(staff, _cut(staff), mail_route="forward", reply_route="ours")
    assert STAFF_LINE not in _page(staff)

    class _Held:
        def exists(self) -> bool:
            return True

    monkeypatch.setattr("connector.replies.waiting", lambda _id: _Held())
    assert STAFF_LINE in _page(staff)


def test_card_links_each_flow_to_its_settings_and_says_not_received_yet(db: None) -> None:
    admin = seat("alpha", role="admin")
    line = stored(admin, HELP.mail)
    with with_tenant(admin.tenant):
        MailConnection.objects.filter(pk=line.pk).update(scopes=["Mail.Send", "Mail.Read"])
    _flow(admin, line, mail_route="mailbox")
    page = admin.client.get(admin.url("settings/mailbox/")).content.decode()
    assert f'href="{admin.url("settings/flow/")}#ml-quote-h"' in page  # #148-24
    assert "아직 안 받음" in page and "처음 연결" in page  # #148-32·31


def test_waiting_links_go_to_every_flow_and_the_alert_skips_links_nobody_can_open() -> None:
    from django.template.loader import render_to_string

    from intake.mailbox_page import Link, Waiting

    held = Waiting(3, (Link("견적 문의", 2, "/a/"), Link("발주", 1, "/b/")))
    html = render_to_string("intake/_waiting.html", {"w": held})
    assert 'href="/a/"' in html and 'href="/b/"' in html and "대기 답장" in html  # #148-42
    solo = Waiting(1, (Link("견적 문의", 1, "/a/"),))
    one = render_to_string("intake/_waiting.html", {"w": solo})
    assert one.count("<a ") == 1


def test_alert_mail_has_no_link_for_an_admin_who_cannot_open_the_screen(db: None) -> None:
    from sandcorp_kit.core.context import current_tenant

    from intake import mailbox_alert

    admin = seat("alpha", role="admin")
    with with_tenant(admin.tenant):
        line = stored(admin, HELP.mail, status="needs_reconnect", reason="invalid_grant")
        assert mailbox_alert._recipients()  # 관리자는 둘 다 연다
        assert all(v == (True, True) for v in mailbox_alert._recipients().values())
        tenant = current_tenant()
        full = mailbox_alert._body(tenant, line, "invalid_grant", fix=True, see=True)
        bare = mailbox_alert._body(tenant, line, "invalid_grant", fix=False, see=False)
    assert "settings/mailbox/" in full and "settings/mailbox/" not in bare  # #148-41
