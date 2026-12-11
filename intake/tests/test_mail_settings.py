"""흐름 설정의 메일 업무 칸(#89): 시나리오 2(문의 주소·켜기·복사)·13(끄기·다시 발급), 걸러낸 메일,
`flow.manage` 없음 403, 다른 테넌트 404."""

from __future__ import annotations

from collections.abc import Generator
from datetime import timedelta
from typing import Any

import pytest
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import with_tenant

from accounts.testing import Seat, seat
from intake import mail_settings, slack_link
from intake.mailbox_link import Connection
from intake.models import FlowDef, FlowSettings
from intake.tests.slack_fake import FakeSlack
from mailgate import inbound
from mailgate.models import FilteredMail, ForwardingConfirmation, InboundAddress
from mailgate.triage import Reason

PAGE = "settings/flow/"
KEY = "quote_mail"


def _c(cid: str, provider: str, *, read: bool = False, state: str = "connected") -> Connection:
    return Connection(cid, provider, f"{cid}@example.com", state, read, "u", True)  # type: ignore[arg-type]


def test_preselect_puts_receivable_outlook_first_even_without_read() -> None:
    """Gmail 이 먼저 있어도 받기 경로로 쓸 수 있는 Outlook 을 골라 둔다 — 받기 권한이 없어도
    그 자리에서 [받기 권한 더하기]로 간다. 받기 되는 Outlook 이 있으면 그것(#188)."""
    gmail, fresh, read = _c("g", "google"), _c("o", "microsoft"), _c("r", "microsoft", read=True)
    assert mail_settings._preselect([gmail, fresh]) == "o"
    assert mail_settings._preselect([gmail, fresh, read]) == "r"
    assert mail_settings._preselect([_c("b", "microsoft", state="needs_reconnect"), gmail]) == "g"
    assert mail_settings._preselect([]) == ""


def test_receive_block_follows_the_connection() -> None:
    """받기 경로 「연결 메일함」의 꺼짐 까닭 — 서버와 스크립트(연결마다 `block`)가 같이 쓴다
    (#188)."""
    gmail, outlook = _c("g", "google"), _c("o", "microsoft")
    both = [gmail, outlook]
    assert mail_settings.receive_block(gmail, both) == mail_settings.GMAIL_SEND_ONLY
    assert mail_settings.receive_block(outlook, both) == ""
    assert mail_settings.receive_block(None, both) == ""
    assert mail_settings.receive_block(None, []) == mail_settings.NO_CONNECTION


def test_route_block_is_one_rule_for_both_directions() -> None:
    """받기 `mailbox`·보내기 `customer` 의 꺼짐 까닭은 한 규칙(#191): 연결이 없으면 둘 다,
    Gmail 은 받기만 막는다. 메일 서비스 길은 막지 않는다."""
    gmail = _c("g", "google")
    for route in ("mailbox", "customer"):
        assert mail_settings.route_block(route, None, []) == mail_settings.NO_CONNECTION
    assert mail_settings.route_block("customer", gmail, [gmail]) == ""
    assert mail_settings.route_block("mailbox", gmail, [gmail]) == mail_settings.GMAIL_SEND_ONLY
    assert mail_settings.route_block("forward", None, []) == ""
    assert mail_settings.route_block("ours", None, []) == ""


@pytest.fixture(autouse=True)
def _slack() -> Generator[None]:
    old = slack_link.use(FakeSlack())
    yield
    slack_link.use(old)


@pytest.fixture
def admin(db: None) -> Seat:
    who = seat("alpha", role="admin")
    with with_tenant(who.tenant):
        FlowDef.objects.create(key=KEY, name="견적 문의", source="mail", target="mail_reply")
        FlowSettings(flow=KEY, enabled=False).save()
        inbound.issue(KEY)
    return who


def _settings(who: Seat) -> FlowSettings:
    with with_tenant(who.tenant):
        return FlowSettings.current(KEY)


def _address(who: Seat) -> str:
    with with_tenant(who.tenant):
        found = inbound.active(KEY)
        assert found is not None
        return found.address


def _post(who: Seat, action: str, **data: str) -> Any:
    return who.client.post(who.url(PAGE), {"action": action, "flow": KEY, **data})


def test_scenario_2_inquiry_then_on_with_copy(admin: Seat) -> None:
    body = admin.client.get(admin.url(PAGE)).content.decode()
    addr = _address(admin)
    assert '<h2 id="ml-quote_mail-h" class="sc-panel-title">견적 문의</h2>' in body
    copy = f'data-copy="{addr}" aria-label="받는 주소 복사" aria-describedby="ml-{KEY}-addr-m">'
    assert copy in body
    assert f'id="ml-{KEY}-addr-m">{mail_settings.FORWARD_HINT}</p>' in body  # #128·#190
    assert f'id="ml-{KEY}-fwd">{mail_settings.NOT_FORWARDED}</p>' in body
    assert '<span class="sc-badge sc-badge--neutral">꺼짐</span>' in body
    assert "reply@example.test" in body and "500통" in body and "90일" in body

    r = _post(admin, "mail_switch", on="1")  # 문의 주소 없이 켜기
    assert r.status_code == 400
    assert "켜려면 문의 주소가 있어야 합니다." in r.content.decode()
    assert _settings(admin).enabled is False

    r = _post(
        admin,
        "mail_save",
        inquiry=" Help@Example.com ",
        staff="kim@example.com\nlee@example.com, kim@example.com",
    )
    assert (r.status_code, r["Location"]) == (303, admin.url(PAGE))
    saved = _settings(admin)
    assert (saved.inquiry_address, saved.staff_addresses) == (
        "help@example.com",
        ["kim@example.com", "lee@example.com"],
    )
    r = _post(admin, "mail_switch", on="1")
    assert r.status_code == 303 and _settings(admin).enabled is True
    body = admin.client.get(admin.url(PAGE)).content.decode()
    # 켜기는 막지 않고, 아직 전달이 없으면 함께 말한다(#190)
    on = f"견적 문의 켰습니다 · {mail_settings.NOT_FORWARDED}"
    assert f'<span class="sc-savebar-text" id="ax-toast-text">{on}</span>' in body
    assert '<span class="sc-badge sc-badge--success">켜짐</span>' in body
    # Reply-To 는 보낸 계정과 왜 다른지 한 줄로(#195) — 길 뜻 줄과 같은 말
    hint = mail_settings.REPLY_TO_HINT
    assert (
        f'<dt>Reply-To</dt><dd><span class="ax-mono">help@example.com</span>'
        f'<span class="sc-field-hint">{hint}</span></dd>'
    ) in body
    assert all(hint in mail_settings.ROUTE_HINTS[k] for k in ("ours", "customer"))


def test_forward_state_shows_last_arrival_at_the_live_address(admin: Seat) -> None:
    """전달이 걸렸는지 — 지금 받는 주소로 온 전달 확인 메일·걸러낸 메일이 있으면 마지막 때, 옛
    받는 주소로 온 것은 셈하지 않는다. 그때 켜기 알림은 덧말 없이(#190)."""
    with with_tenant(admin.tenant):
        FilteredMail.objects.create(flow=KEY, reason=Reason.ROUTE_CHANGED, sender_hash="x")
    body = admin.client.get(admin.url(PAGE)).content.decode()
    assert f'id="ml-{KEY}-fwd">{mail_settings.NOT_FORWARDED}</p>' in body
    with with_tenant(admin.tenant):
        ForwardingConfirmation.objects.create(flow=KEY, at=now() + timedelta(minutes=1))
    body = admin.client.get(admin.url(PAGE)).content.decode()
    assert f'id="ml-{KEY}-fwd">마지막 전달 <span class="ax-mono">' in body
    _post(admin, "mail_save", inquiry="help@example.com")
    _post(admin, "mail_switch", on="1")
    body = admin.client.get(admin.url(PAGE)).content.decode()
    assert '<span class="sc-savebar-text" id="ax-toast-text">견적 문의 켰습니다</span>' in body


def test_bad_addresses_are_field_errors_and_nothing_saved(admin: Seat) -> None:
    r = _post(admin, "mail_save", inquiry="help@", staff="kim@example.com\n이상한값")
    body = r.content.decode()
    assert r.status_code == 400
    assert 'id="ml-quote_mail-inq-m" role="alert">메일 주소 꼴이 아닙니다.</p>' in body
    assert "메일 주소 꼴이 아닙니다. 이상한값" in body
    assert (
        'aria-describedby="ml-quote_mail-staff-m" aria-invalid="true">kim@example.com\n이상한값'
        in body
    )
    assert _settings(admin).staff_addresses == []


def test_scenario_13_off_and_reissue(admin: Seat) -> None:
    _post(admin, "mail_save", inquiry="help@example.com")
    _post(admin, "mail_switch", on="1")
    old = _address(admin)
    body = admin.client.get(admin.url(PAGE)).content.decode()
    assert "<strong>되돌릴 수 없습니다.</strong>" in body
    assert 'data-open="ml-quote_mail-reissue" aria-haspopup="dialog">다시 발급</button>' in body
    assert "confirm(" not in body

    r = _post(admin, "mail_reissue")
    assert r.status_code == 303
    new = _address(admin)
    assert new != old and new.startswith("alpha-")
    with with_tenant(admin.tenant):
        assert InboundAddress.objects.get(address=old).retired_at is not None
    body = admin.client.get(admin.url(PAGE)).content.decode()
    assert f"새 받는 주소를 발급했습니다. {new}" in body and f'data-copy="{new}"' in body

    _post(admin, "mail_switch", on="0")
    assert _settings(admin).enabled is False


def test_filtered_last_7_days_shown_while_off(admin: Seat) -> None:
    with with_tenant(admin.tenant):
        FilteredMail.objects.create(
            flow=KEY, reason=Reason.OFF, sender_hash="4c1b" + "0" * 57 + "7e9"
        )
        FilteredMail.objects.create(flow=KEY, reason=Reason.SPAM, sender_hash="f" * 64)
        FilteredMail.objects.filter(reason=Reason.SPAM).update(at=now() - timedelta(days=8))
    body = admin.client.get(admin.url(PAGE)).content.decode()
    assert "걸러낸 메일 1&nbsp;" in body
    assert '<td>꺼짐</td><td class="ax-mono">4c1b…7e9</td>' in body
    assert "스팸" not in body


def test_staff_cannot_open_and_other_tenant_sees_nothing(admin: Seat) -> None:
    old = _address(admin)
    staff = seat("alpha", role="staff")
    assert staff.client.get(staff.url(PAGE)).status_code == 403
    assert _post(staff, "mail_reissue").status_code == 403

    other = seat("bravo", role="admin")
    body = other.client.get(other.url(PAGE)).content.decode()
    assert "견적 문의" not in body and old not in body
    assert _post(other, "mail_reissue").status_code == 404
    assert _post(other, "mail_switch", on="0").status_code == 404
    assert _address(admin) == old


def test_routes_say_what_they_mean_and_where_to_connect(admin: Seat) -> None:
    """경로마다 뜻 한 줄, 허용됐지만 메일 연결이 없어 꺼진 메일함 길은 까닭과 「메일 연결」
    링크(#191). 허용 안 된 길은 그리지 않는다."""
    with with_tenant(admin.tenant):
        FlowDef.objects.filter(key=KEY).update(inlets=["forward"], outlets=["ours"])
    body = admin.client.get(admin.url(PAGE)).content.decode()
    for route in ("forward", "ours"):
        assert mail_settings.ROUTE_HINTS[route] in body
    assert (
        "연결 메일함" not in body
        and admin.url("settings/mailbox/") not in body.split("받기 경로")[1]
    )

    with with_tenant(admin.tenant):
        FlowDef.objects.filter(key=KEY).update(
            inlets=["forward", "mailbox"], outlets=["ours", "customer"]
        )
    body = admin.client.get(admin.url(PAGE)).content.decode()
    assert 'name="mail_route" value="mailbox" disabled' in body
    assert 'name="reply_route" value="customer" disabled' in body
    assert f'<small class="ax-muted">{mail_settings.NO_CONNECTION}</small>' in body
    hint = f'id="ml-{KEY}-mail_route-m"><a href="{admin.url("settings/mailbox/")}">메일 연결</a>'
    assert hint in body and "연결 없이 지금 길로 받고 보냅니다" in body
