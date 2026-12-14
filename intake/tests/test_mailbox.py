"""관리자 「메일 연결」 화면과 업무 칸의 연결·폴더·필터(#103·#104).

연결은 키트 `kit_mailbox` 이고 공급자는 키트 가짜(`FakeProviders`, `use_network`)다 — 앱 화면에서
허락 화면·키트 콜백·앱 돌아오는 길까지 실제로 돈다.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from datetime import datetime, timedelta
from typing import Any

import pytest
from django.core import mail
from django.core.mail.backends.locmem import EmailBackend
from django.utils import timezone
from sandcorp_kit.core import shutdown, worker
from sandcorp_kit.core.clock import clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import NotPermitted
from sandcorp_kit.core.models import Membership, Tenant
from sandcorp_kit.mailbox import service
from sandcorp_kit.mailbox.models import MailConnection
from sandcorp_kit.mailbox.provider import Folder
from sandcorp_kit.mailbox.testing import FakeProviders

from accounts import members
from accounts.models import Invite
from accounts.testing import Seat, seat
from connector import replies
from intake import mail_settings, mailbox_link, mailbox_page
from intake.models import FlowDef, FlowSettings, MailboxAlert, MailboxPoll
from intake.tests.mailbox_kit import (
    ASK,
    CALLBACK,
    CS,
    FLOW,
    HELP,
    PAGE,
    SALES,
    SENT,
    connect,
    go,
    line,
    providers,
    returned,
    stored,
    with_read,
)


@pytest.fixture
def fakes() -> Iterator[FakeProviders]:
    with providers() as f:
        yield f


@pytest.fixture
def admin(db: None) -> Seat:
    return seat("alpha", role="admin")


def said(title: str) -> str:
    """메일 연결 화면 결과 알림의 제목(초점 자리 설명으로 붙는 id 와 함께, #179)."""
    return f'<strong id="mb-note-t">{title}</strong>'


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


def _invalidate(
    who: Seat, fakes: FakeProviders, commits: Callable[..., Any], code: str = "invalid_grant"
) -> None:
    """공급자가 갱신 토큰을 받지 않는다(메일 계정에서 권한을 거둠) — 키트가 줄을 멈춘다."""
    fakes.tamper["token_error"], fakes.tamper["token_error_code"] = 400, code
    with commits(execute=True), with_tenant(who.tenant), pytest.raises(NotPermitted):
        service.ensure_access(line(who), force=True)
    fakes.tamper.clear()


def test_only_flow_manage_opens_and_other_tenant_hidden(admin: Seat, fakes: FakeProviders) -> None:
    connect(admin, fakes)
    beta = seat("beta", role="admin")
    connect(beta, fakes, account="sales")
    staff = seat("alpha", role="staff")
    assert staff.client.get(staff.url(PAGE)).status_code == 403
    r = staff.client.post(staff.url(PAGE), {"action": "disconnect", "id": line(admin).pk})
    assert r.status_code == 403
    assert line(admin).status == "connected"
    assert "메일 연결" not in staff.client.get(staff.url()).content.decode()

    body = admin.client.get(admin.url(PAGE)).content.decode()
    assert '<h1 class="sc-page-head-title">메일 연결</h1>' in body
    assert f'href="/t/alpha/{PAGE}" title="메일 연결" aria-current="page"' in body
    assert HELP.mail in body and SALES.mail not in body
    theirs = line(beta, SALES.mail).pk
    for action in ("disconnect", "reconnect", "read"):
        r = admin.client.post(admin.url(PAGE), {"action": action, "id": theirs})
        assert r.status_code == 404
    assert line(beta, SALES.mail).status == "connected"


def test_scenario_1_connect_outlook_and_gmail(admin: Seat, fakes: FakeProviders) -> None:
    body = admin.client.get(admin.url(PAGE)).content.decode()
    assert "연결된 메일 계정이 없습니다" in body
    assert ">Outlook 연결</button>" in body and ">Gmail 연결</button>" in body
    # 연결 전에 Outlook 은 보내기부터라는 것을 알린다(#158)
    assert "Outlook 은 먼저 보내기만 연결됩니다." in body
    assert "연결한 뒤 [받기 권한 더하기]를 누르세요." in body

    body = connect(admin, fakes)
    assert said(f"연결됨: {HELP.mail}") in body and 'role="status"' in body
    assert 'id="mb-h" tabindex="-1" data-focus' in body
    assert '<span class="sc-badge sc-badge--success">연결됨</span>' in body
    assert "<dt>범위</dt><dd>보내기</dd>" in body and "받지 않음" in body
    assert f'aria-label="{HELP.mail} 받기 권한 더하기"' in body
    assert "<strong>받기는 권한을 더해야 합니다</strong><p>Outlook 연결은 보내기부터" in body
    assert body.count("받기 권한 더하기</button>") == 1  # 알림 안 단추 하나로 바로 이어진다
    assert "<dd>alpha 상사 관리자" not in body and "admin" in body  # 연결한 사람(메일 앞부분)

    body = connect(admin, fakes, provider="google", account="cs")
    assert said(f"연결됨: {CS.mail}") in body
    assert f'aria-label="{CS.mail} 받기 권한 더하기"' not in body
    body = with_read(admin, fakes)
    assert "받기는 권한을 더해야 합니다" not in body and "받기 권한 더하기</button>" not in body
    assert line(admin, CS.mail).scopes  # 키트 줄에 허락 범위
    body = admin.client.get(admin.url(PAGE)).content.decode()
    assert " data-focus" not in body  # 결과는 한 번만


def test_scenario_1_2_failures_say_why(admin: Seat, fakes: FakeProviders) -> None:
    def failed(**choice: object) -> str:
        return connect(admin, fakes, **choice)  # type: ignore[arg-type]

    def title(reason: str) -> str:
        return said(mailbox_page.FAILURES[reason][0])

    assert title("cancelled") in failed(deny=True)
    assert title("scope_missing") in failed(partial=True)
    fakes.tamper["token_error"] = 500
    assert title("provider_error") in failed()

    body = failed(admin_consent="65001")
    assert said("회사 관리자 승인이 필요합니다") in body and 'role="alert"' in body
    assert 'aria-label="관리자 동의 주소 복사"' in body and "adminconsent" in body

    r = admin.client.post(admin.url(PAGE), {"action": "connect", "provider": "microsoft"})
    query = fakes.authorize(r["Location"], account="help")
    assert title("state_mismatch") in returned(admin, query | {"state": "x.y"})

    connect(admin, fakes)
    assert title("already_connected") in failed()
    beta = seat("beta", role="admin")
    body = connect(beta, fakes)  # 다른 회사에 연결된 계정
    assert said("이 계정은 연결할 수 없습니다") in body
    with with_tenant(beta.tenant):
        assert not MailConnection.objects.exists()


def test_back_without_started_connect_goes_home(admin: Seat) -> None:
    r = admin.client.get("/mailbox/back/?mailbox=connected")
    assert (r.status_code, r["Location"]) == (303, "/")


def _also(who: Seat, slug: str) -> Seat:
    """같은 사람·같은 브라우저(세션)로 다른 테넌트의 관리자."""
    tenant = Tenant.objects.create(slug=slug, name=f"{slug} 상사")
    with with_tenant(tenant):
        invite = Invite.objects.create(email=who.user.email, role="admin")
    members.accept(invite, who.user)
    return Seat(tenant, who.user, who.client)


def test_two_tabs_connect_two_tenants_at_once(admin: Seat, fakes: FakeProviders) -> None:
    beta = _also(admin, "beta")
    start = {"action": "connect", "provider": "microsoft"}
    tab_a = admin.client.post(admin.url(PAGE), start)
    tab_b = beta.client.post(beta.url(PAGE), start)
    redo = admin.client.post(admin.url(PAGE), {"action": "connect", "provider": "microsoft"})
    assert tab_a.status_code == tab_b.status_code == redo.status_code == 303

    body = returned(beta, fakes.authorize(tab_b["Location"], account="sales"))  # 늦게 연 탭 먼저
    assert said(f"연결됨: {SALES.mail}") in body and 'href="/t/beta/' in body
    body = returned(admin, fakes.authorize(tab_a["Location"], account="help"))
    assert said(f"연결됨: {HELP.mail}") in body and 'href="/t/alpha/' in body
    assert line(beta, SALES.mail).tenant_id == beta.tenant.pk
    assert line(admin).tenant_id == admin.tenant.pk

    body = returned(admin, fakes.authorize(redo["Location"], account="help"))  # 남은 시작 하나
    assert said(mailbox_page.FAILURES["already_connected"][0]) in body

    r = admin.client.post(admin.url(PAGE), {"action": "reconnect", "id": line(admin).pk})
    r2 = beta.client.post(beta.url(PAGE), {"action": "read", "id": line(beta, SALES.mail).pk})
    body = returned(admin, fakes.authorize(r["Location"], account="help"))
    assert said(f"다시 연결됨: {HELP.mail}") in body and 'href="/t/alpha/' in body
    body = returned(beta, fakes.authorize(r2["Location"], account="sales"))
    assert said(f"받기 권한을 더했습니다: {SALES.mail}") in body
    assert "Mail.Read" in line(beta, SALES.mail).scopes


GERMAN = (  # 표시 이름이 다른 말인 사서함 — 종류는 id 로만 붙는다
    ("de-in", "Posteingang", "", "inbox"),
    ("de-q", "Anfragen", "de-in", None),
    ("de-sent", "Gesendete Elemente", "", "sentitems"),
    ("de-draft", "Entwürfe", "", "drafts"),
    ("de-junk", "Junk-E-Mail", "", "junkemail"),
    ("de-del", "Gelöschte Elemente", "", "deleteditems"),
    ("de-del-old", "Alt", "de-del", None),
    ("de-mine", "Sent Items", "", None),  # 이름만 보낸 편지함 — 사람이 만든 폴더
)


def test_folders_by_kind_not_name_and_subfolder_path(admin: Seat, fakes: FakeProviders) -> None:
    connect(admin, fakes, account="sales")
    with_read(admin, fakes, SALES.mail, account="sales")
    for fid, name, parent, kind in GERMAN:
        fakes.put_folder("sales", fid, name, parent=parent, kind=kind)
    sales = line(admin, SALES.mail).pk
    with with_tenant(admin.tenant):
        got = mailbox_link.folders(sales)
    assert [(f.id, f.name) for f in got] == [
        ("de-in", "Posteingang"), ("de-q", "Posteingang / Anfragen"), ("de-mine", "Sent Items"),
    ]  # fmt: skip
    assert not got.truncated

    _mail_flow(admin, mailbox_id=sales, mail_route="mailbox", reply_route="customer")
    post = {"action": "mail_save", "flow": "ask", "inquiry": SALES.mail, "staff": "",
            "reply_route": "customer", "mail_route": "mailbox", "mailbox": sales}  # fmt: skip
    for refused in ("de-sent", "de-junk", "de-del-old"):
        r = admin.client.post(admin.url(FLOW), post | {"folder": refused})
        assert r.status_code == 400 and "폴더를 고르세요." in r.content.decode()
    body = admin.client.get(admin.url(FLOW)).content.decode()
    assert '<option value="de-q">Posteingang / Anfragen</option>' in body
    assert '<p class="sc-field-hint" role="status" data-truncated hidden>' in body
    assert admin.client.post(admin.url(FLOW), post | {"folder": "de-q"}).status_code == 303
    s = _settings(admin)
    assert (s.mailbox_folder_id, s.mailbox_folder_name) == ("de-q", "Posteingang / Anfragen")


def test_truncated_folder_list_says_only_some_shown(
    admin: Seat, fakes: FakeProviders, monkeypatch: pytest.MonkeyPatch
) -> None:
    connect(admin, fakes)
    with_read(admin, fakes)
    _mail_flow(admin, mailbox_id=line(admin).pk, mail_route="mailbox", reply_route="customer")
    cut = [Folder("f1", "Inbox", "root", ("Inbox",), "inbox", truncated=True)]
    monkeypatch.setattr(service, "list_folders", lambda _line: cut)
    body = admin.client.get(admin.url(FLOW)).content.decode()
    assert (
        '<p class="sc-field-hint" role="status" data-truncated>폴더가 많아 일부만 보입니다</p>'
        in body
    )


def test_scenario_3_add_read_then_pick_folder(admin: Seat, fakes: FakeProviders) -> None:
    connect(admin, fakes)
    connect(admin, fakes, provider="google", account="cs")
    help_id, cs_id = line(admin).pk, line(admin, CS.mail).pk
    _mail_flow(admin, mailbox_id=cs_id, mail_route="mailbox", reply_route="customer")
    _mail_flow(admin, "order", "주문 메일")
    post = {"action": "mail_save", "flow": "ask", "inquiry": HELP.mail, "staff": "",
            "reply_route": "customer", "mail_route": "mailbox"}  # fmt: skip

    r = admin.client.post(admin.url(FLOW), post | {"mailbox": cs_id})
    assert r.status_code == 400
    assert "Gmail 연결은 받는 곳으로 고를 수 없습니다. 보내기만 됩니다." in r.content.decode()
    r = admin.client.post(admin.url(FLOW), post | {"mailbox": help_id})
    assert "받기 권한을 더해야 합니다." in r.content.decode()

    read = {"action": "mailbox_read", "flow": "ask", "mailbox": help_id}
    body = go(admin, fakes, read, path=FLOW)
    assert f'<strong id="ml-ask-note-t">받기 권한을 더했습니다: {HELP.mail}</strong>' in body
    assert 'name="folder" aria-describedby="ml-ask-folder-m" data-focus' in body
    assert f'<option value="{ASK}">문의</option>' in body
    assert SENT not in body  # 보낸 편지함은 고를 수 없다
    assert _settings(admin).mailbox_id == help_id
    assert line(admin).status == "connected" and "Mail.Read" in line(admin).scopes

    r = admin.client.post(admin.url(FLOW), post | {"mailbox": help_id, "folder": ASK})
    assert r.status_code == 303
    s = _settings(admin)
    assert (s.mail_route, s.reply_route, s.mailbox_folder_name) == ("mailbox", "customer", "문의")
    with with_tenant(admin.tenant):
        out = replies.outlet("ask")
        assert out == {"route": "customer", "connection_id": help_id, "account": HELP.mail}
        assert mail_settings.reply_sender(**out) == f"{HELP.mail} · Outlook"

    other = post | {"flow": "order", "mailbox": help_id, "folder": ASK}
    r = admin.client.post(admin.url(FLOW), other)
    assert r.status_code == 400 and "다른 업무가 쓰고 있습니다 (문의 응대)." in r.content.decode()

    body = admin.client.get(admin.url(PAGE)).content.decode()
    assert "<dt>범위</dt><dd>보내기 · 받기</dd>" in body and "문의 응대 (받기·보내기)" in body


def test_save_error_focuses_the_first_wrong_mailbox_field(
    admin: Seat, fakes: FakeProviders
) -> None:
    """저장 실패면 초점(`data-focus`)은 오류 난 첫 칸 하나, 오류 alert 도 하나(#147)."""
    connect(admin, fakes)
    connect(admin, fakes, provider="google", account="cs")
    with_read(admin, fakes)
    help_id, cs_id = line(admin).pk, line(admin, CS.mail).pk
    _mail_flow(admin)
    post = {"action": "mail_save", "flow": "ask", "inquiry": HELP.mail, "staff": "",
            "reply_route": "ours", "mail_route": "mailbox"}  # fmt: skip
    cases: tuple[tuple[dict[str, str], str], ...] = (
        ({"mailbox": help_id}, 'name="folder" aria-describedby="ml-ask-folder-m"'
                               ' aria-invalid="true" data-focus'),
        ({}, 'name="mailbox" aria-describedby="ml-ask-mbx-m" aria-invalid="true" data-focus'),
        ({"mailbox": cs_id}, 'name="mail_route" value="mailbox" checked data-focus'),
        ({"mailbox": help_id, "folder": ASK, "inquiry": "x"},
         'aria-invalid="true" data-focus>'),  # 문의 주소 칸은 그대로
    )  # fmt: skip
    for extra, focused in cases:
        body = admin.client.post(admin.url(FLOW), post | extra).content.decode()
        assert focused in body, extra
        assert body.count(" data-focus") == 1 and body.count('role="alert"') == 1, extra


def test_mailbox_route_folder_shows_up_front_and_survives_route_round_trip(
    admin: Seat, fakes: FakeProviders
) -> None:
    """연결 메일함 경로의 연결·폴더 칸은 다른 경로일 때도 그려져(스크립트가 숨기기만) 한 번 저장으로
    끝나고, 경로를 바꿨다 돌아와도 저장된 폴더가 남는다(#157)."""
    connect(admin, fakes)
    with_read(admin, fakes)
    help_id = line(admin).pk
    _mail_flow(admin)  # 자동 전달 · 연결 고르지 않음
    body = admin.client.get(admin.url(FLOW)).content.decode()
    assert f'<option value="{help_id}" selected>{HELP.mail} · Outlook</option>' in body
    assert '<div class="mb-inlet" data-route="mailbox">' in body
    assert f'<option value="{ASK}">문의</option>' in body

    post = {"action": "mail_save", "flow": "ask", "inquiry": HELP.mail, "staff": "",
            "reply_route": "ours", "mailbox": help_id, "folder": ASK,
            "inquiry_only": "1"}  # fmt: skip
    r = admin.client.post(admin.url(FLOW), post | {"mail_route": "forward"})
    assert r.status_code == 303 and _settings(admin).mailbox_id == ""  # 골라 두기만 한 연결
    r = admin.client.post(admin.url(FLOW), post | {"mail_route": "mailbox"})
    assert r.status_code == 303  # 저장 한 번
    assert (_settings(admin).mailbox_id, _settings(admin).mailbox_folder_id) == (help_id, ASK)

    r = admin.client.post(admin.url(FLOW), post | {"mail_route": "forward", "folder": ""})
    assert r.status_code == 303 and _settings(admin).mailbox_folder_id == ASK
    body = admin.client.get(admin.url(FLOW)).content.decode()
    assert f'<option value="{ASK}" selected>문의</option>' in body
    back = {k: v for k, v in post.items() if k != "folder"} | {"mail_route": "mailbox"}
    r = admin.client.post(admin.url(FLOW), back | {"inquiry": "x"})  # 폴더 칸이 안 실려 와도
    assert f'<option value="{ASK}" selected>문의</option>' in r.content.decode()
    r = admin.client.post(admin.url(FLOW), post | {"mail_route": "mailbox"})
    s = _settings(admin)
    assert (s.mail_route, s.mailbox_folder_id, s.mailbox_folder_name) == ("mailbox", ASK, "문의")


def test_extend_with_other_account_is_refused(admin: Seat, fakes: FakeProviders) -> None:
    connect(admin, fakes)
    body = with_read(admin, fakes, account="sales")
    assert said("처음 연결한 계정으로만 다시 연결할 수 있습니다") in body
    assert "Mail.Read" not in line(admin).scopes


def test_scenario_10_11_revoked_mails_admins_once_then_same_account_only(
    admin: Seat, fakes: FakeProviders, django_capture_on_commit_callbacks: Callable[..., Any]
) -> None:
    commits = django_capture_on_commit_callbacks
    connect(admin, fakes)
    with_read(admin, fakes)
    secrets = set(fakes.access) | set(fakes.refresh)
    mail.outbox.clear()
    _invalidate(admin, fakes, commits)
    assert (line(admin).status, line(admin).reason) == ("needs_reconnect", "invalid_grant")
    assert mail.outbox == []  # 요청 안에서 보내지 않는다 — 알림과 함께 남긴 일감
    worker.run_once("test")
    [sent] = mail.outbox
    assert sent.subject == "메일 연결을 다시 해야 합니다" and sent.to == [
        "admin@alpha.example.test"
    ]
    assert HELP.mail in sent.body and mailbox_page.REASONS["invalid_grant"] in sent.body
    # 메뉴 이름 그대로(「관리 › 메일 연결」)와 그 화면의 절대 주소(#156)
    assert "관리 › 메일 연결에서 [다시 연결]" in sent.body and "설정 →" not in sent.body
    assert f"https://ax.example.test{admin.url(PAGE)}" in sent.body
    assert not any(s in sent.body for s in secrets)

    body = admin.client.get(admin.url(PAGE)).content.decode()
    assert '<span class="sc-badge sc-badge--danger">다시 연결 필요</span>' in body
    assert mailbox_page.REASONS["invalid_grant"] in body and " · 멈춤" in body
    pk = line(admin).pk
    body = go(admin, fakes, {"action": "reconnect", "id": pk}, account="sales")
    assert said("처음 연결한 계정으로만 다시 연결할 수 있습니다") in body
    assert line(admin).status == "needs_reconnect"

    body = go(admin, fakes, {"action": "reconnect", "id": pk})
    assert said(f"다시 연결됨: {HELP.mail}") in body
    assert line(admin).status == "connected" and line(admin).pk == pk

    _invalidate(admin, fakes, commits)  # 같은 날 또 — 메일은 하루 한 번
    worker.run_once("test")
    assert len(mail.outbox) == 1
    go(admin, fakes, {"action": "reconnect", "id": pk})
    clock().advance(25 * 3600)  # type: ignore[attr-defined]
    _invalidate(admin, fakes, commits, "consent_required")
    worker.run_once("test")
    assert len(mail.outbox) == 2
    with with_tenant(admin.tenant):
        alerts = list(MailboxAlert.objects.order_by("at").values_list("reason", "mailed"))
    assert alerts == [("invalid_grant", True), ("invalid_grant", False), ("consent_required", True)]


def test_alert_mail_cut_while_sending_is_not_sent_again(
    admin: Seat, fakes: FakeProviders, monkeypatch: pytest.MonkeyPatch
) -> None:
    from intake import mailbox_alert

    connect(admin, fakes)
    mail.outbox.clear()
    deliver = EmailBackend.send_messages

    def cut(self: EmailBackend, messages: list[Any]) -> int:
        deliver(self, messages)  # 메일 서버는 받았다
        raise shutdown.Interrupted

    monkeypatch.setattr(EmailBackend, "send_messages", cut)
    mailbox_alert.on_invalidated(None, line(admin), "invalid_grant")
    with pytest.raises(shutdown.Interrupted):
        worker.run_once("test")
    shutdown.reset()
    worker.run_once("test")  # 새 worker
    assert len(mail.outbox) == 1


@pytest.mark.parametrize("delivered", [1, 0])
def test_alert_counts_as_mailed_when_any_permission_group_got_it(
    admin: Seat, fakes: FakeProviders, monkeypatch: pytest.MonkeyPatch, delivered: int
) -> None:
    """권한 묶음별로 보내다 하나만 못 갔어도 이미 받은 사람이 다음 끊김에 또 받지 않는다."""
    from accounts import mailing
    from intake import mailbox_alert

    connect(admin, fakes)
    sent: list[list[str]] = []

    def send(subject: str, body: str, to: list[str], **_: object) -> bool:
        sent.append(list(to))
        return len(sent) <= delivered  # 앞의 `delivered` 묶음만 갔다

    monkeypatch.setattr(
        mailbox_alert,
        "_recipients",
        lambda: {"a@example.test": (True, True), "b@example.test": (False, False)},
    )
    monkeypatch.setattr(mailing, "send", send)
    mailbox_alert.on_invalidated(None, line(admin), "invalid_grant")
    worker.run_once("test")
    assert len(sent) == 2
    with with_tenant(admin.tenant):
        assert list(MailboxAlert.objects.values_list("mailed", flat=True)) == [bool(delivered)]


def _local(at: datetime) -> str:
    return f"{timezone.localtime(at):%-m월 %-d일 %H:%M}"


def test_broken_card_counts_days_from_since_and_gap_warning_waits_for_reconnect(
    admin: Seat,
) -> None:
    """끊김 카드의 「…부터」와 기간은 같은 값(`since`)에서 — 일부만 메웠다는 경고는 연결된
    뒤에만 보인다(#156)."""
    t = clock().now()
    since = t - timedelta(days=9, hours=1)
    c = stored(admin, HELP.mail, status="needs_reconnect", reason="invalid_grant", reason_at=since)
    with with_tenant(admin.tenant):
        MailboxPoll.objects.create(connection_id=c.pk, gap_days=9, gap_at=t - timedelta(days=1))
    body = admin.client.get(admin.url(PAGE)).content.decode()
    assert f'{_local(since)}</span>부터(<span class="ax-mono">9</span>일 지남).' in body
    assert "다시 연결하면 최근 7일치까지만 받을 수 있습니다." in body
    assert "일 끊겨" not in body and "받았습니다" not in body  # 아직 다시 연결 전

    with with_tenant(admin.tenant):
        MailConnection.objects.filter(pk=c.pk).update(reason_at=t - timedelta(hours=1))
    body = admin.client.get(admin.url(PAGE)).content.decode()
    assert "</span>부터. 받기가 멈췄습니다." in body and "지남" not in body and "7일치" not in body

    with with_tenant(admin.tenant):
        MailConnection.objects.filter(pk=c.pk).update(status="connected", reason="", reason_at=None)
    body = admin.client.get(admin.url(PAGE)).content.decode()
    assert "<strong>9일 끊겨 일부 메일을 못 받았을 수 있습니다</strong>" in body
    assert f"{_local(t - timedelta(days=1))}</span>에 받기를 다시 시작하며 최근 7일치만" in body
    assert f'이 안내는 <span class="ax-mono">{_local(t + timedelta(days=6))}</span>까지' in body


def test_folder_stays_shown_while_connection_needs_reconnect(
    admin: Seat, fakes: FakeProviders
) -> None:
    """끊긴 동안 흐름 설정은 저장한 폴더를 그대로 보이고 끊김을 알린다 — 그대로 저장해도
    남는다(#156)."""
    connect(admin, fakes)
    with_read(admin, fakes)
    help_id = line(admin).pk
    _mail_flow(admin, mailbox_id=help_id, mail_route="mailbox", reply_route="customer",
               mailbox_folder_id=ASK, mailbox_folder_name="받은 편지함 / 문의")  # fmt: skip
    with with_tenant(admin.tenant):
        MailConnection.objects.filter(pk=help_id).update(status="needs_reconnect")
    body = admin.client.get(admin.url(FLOW)).content.decode()
    assert f"{HELP.mail} · Outlook (다시 연결 필요)</option>" in body
    assert f'<option value="{ASK}" selected>받은 편지함 / 문의</option>' in body
    assert '<option value="">연결을 먼저 고르세요</option>' not in body
    assert "받기 멈춤 · 다시 연결하면 이 폴더에서 다시 받습니다" in body
    assert "<strong>메일 연결을 다시 해야 합니다</strong>" in body

    post = {"action": "mail_save", "flow": "ask", "inquiry": HELP.mail, "staff": "",
            "reply_route": "customer", "mail_route": "mailbox", "mailbox": help_id,
            "folder": ASK, "inquiry_only": "1"}  # fmt: skip
    assert admin.client.post(admin.url(FLOW), post).status_code == 303
    s = _settings(admin)
    assert (s.mailbox_id, s.mailbox_folder_id, s.mailbox_folder_name) == (
        help_id,
        ASK,
        "받은 편지함 / 문의",
    )


def test_scenario_14_disconnect_turns_flows_off_and_routes_back(
    admin: Seat, fakes: FakeProviders
) -> None:
    connect(admin, fakes)
    connect(admin, fakes, provider="google", account="cs")
    help_id = line(admin).pk
    _mail_flow(admin, mailbox_id=help_id, mail_route="mailbox", reply_route="customer",
               mailbox_folder_id=ASK, mailbox_folder_name="문의")  # fmt: skip
    body = admin.client.get(admin.url(PAGE)).content.decode()
    assert (
        f'data-open="mb-{help_id}-cut"' in body and "<strong>되돌릴 수 없습니다.</strong>" in body
    )
    # 확인 창: 꺼질 업무·새 문의 멈춤·받는 곳·보내는 곳이 돌아갈 곳을 쉬운 말로(#171)
    assert (
        "<p>문의 응대 업무를 끕니다. 다시 켤 때까지 새 문의를 받지 않습니다. "
        "받는 곳은 「자동 전달」로 돌아갑니다. 보내는 곳은 「서비스 발송 주소」로 돌아갑니다.</p>"
        in body
    )
    assert "토큰" not in body and "허용되면" not in body

    r = admin.client.post(admin.url(PAGE), {"action": "disconnect", "id": help_id})
    assert r.status_code == 303
    with with_tenant(admin.tenant):
        gone = MailConnection.objects.get(pk=help_id)
    assert (gone.status, gone.refresh_token, gone.access_token) == ("disconnected", "", "")
    assert fakes.revoked == []  # Microsoft 는 철회 호출이 없다 — 토큰만 지운다
    s = _settings(admin)
    assert (s.enabled, s.mail_route, s.reply_route, s.mailbox_id, s.mailbox_folder_id) == (
        False, "forward", "ours", "", ""
    )  # fmt: skip
    body = admin.client.get(admin.url(PAGE)).content.decode()
    assert (
        f"연결을 끊었습니다: {HELP.mail}. 문의 응대 업무를 껐습니다. "
        "다시 켤 때까지 새 문의를 받지 않습니다. 받는 곳을 「자동 전달」로 되돌렸습니다. "
        "보내는 곳을 「서비스 발송 주소」로 되돌렸습니다." in body
    )
    assert HELP.mail not in body.split("연결을 끊었습니다")[0]

    r = admin.client.post(admin.url(PAGE), {"action": "disconnect", "id": line(admin, CS.mail).pk})
    assert r.status_code == 303 and fakes.revoked == [CS]  # Google 은 철회도
    body = admin.client.get(admin.url(PAGE)).content.decode()
    assert "연결된 메일 계정이 없습니다" in body
    r = admin.client.post(admin.url(PAGE), {"action": "reconnect", "id": help_id})
    assert r.status_code == 404  # 끊은 줄은 다시 연결하지 않는다 — 새로 연결


def test_disconnect_spares_flows_that_left_the_mailbox_route(
    admin: Seat, fakes: FakeProviders
) -> None:
    """메일함 길을 떠나 저장해도 연결 id·폴더는 남는다(#157). 그 업무는 연결을 쓰지 않으니 확인 창·
    알림에 없고 끊어도 켜진 채다 — 남은 값만 비운다(#207)."""
    connect(admin, fakes)
    help_id = line(admin).pk
    left = {"mailbox_id": help_id, "mailbox_folder_id": ASK, "mailbox_folder_name": "문의"}
    _mail_flow(admin, mail_route="mailbox", reply_route="customer", **left)
    _mail_flow(admin, "quote", "견적 문의", mailbox_id=help_id, reply_route="customer")
    post = {"action": "mail_save", "flow": "ask", "inquiry": HELP.mail, "staff": "",
            "mail_route": "forward", "reply_route": "ours", "mailbox": help_id}  # fmt: skip
    assert admin.client.post(admin.url(FLOW), post).status_code == 303

    body = admin.client.get(admin.url(PAGE)).content.decode()
    assert "<p>견적 문의 업무를 끕니다." in body and "문의 응대 업무를" not in body

    r = admin.client.post(admin.url(PAGE), {"action": "disconnect", "id": help_id})
    assert r.status_code == 303
    s = _settings(admin)
    assert (s.enabled, s.mail_route, s.reply_route) == (True, "forward", "ours")
    assert (s.mailbox_id, s.mailbox_folder_id, s.mailbox_folder_name) == ("", "", "")
    q = _settings(admin, "quote")
    assert (q.enabled, q.reply_route, q.mailbox_id) == (False, "ours", "")
    body = admin.client.get(admin.url(PAGE)).content.decode()
    assert "견적 문의 업무를 껐습니다." in body and "문의 응대 업무를" not in body


E = mailbox_page.Effect


@pytest.mark.parametrize(
    ("effects", "ask", "said"),
    [
        ([], [], []),
        ([E("문의 응대", True, "자동 전달", None)],
         ["문의 응대 업무를 끕니다. 다시 켤 때까지 새 문의를 받지 않습니다. "
          "받는 곳은 「자동 전달」로 돌아갑니다."],
         ["문의 응대 업무를 껐습니다. 다시 켤 때까지 새 문의를 받지 않습니다. "
          "받는 곳을 「자동 전달」로 되돌렸습니다."]),
        ([E("견적 문의", False, None, mailbox_page.NOWHERE)],
         ["견적 문의: 보내는 곳을 되돌릴 길이 없어 흐름 설정에서 다시 골라야 합니다."],
         ["견적 문의: 보내는 곳을 되돌릴 길이 없어 흐름 설정에서 다시 골라야 합니다."]),
    ],
)  # fmt: skip
def test_disconnect_dialog_and_notice_say_the_same_plan(
    effects: list[mailbox_page.Effect], ask: list[str], said: list[str]
) -> None:
    """끊기 확인 창과 끊은 뒤 알림은 같은 계획에서 — 꺼질 업무, 새 문의 멈춤, 받는 곳·보내는 곳이
    돌아갈 곳(또는 못 돌아감). 「토큰」 낱말은 없다(#171)."""
    assert mailbox_page.tell(effects, done=False) == ask
    assert mailbox_page.tell(effects, done=True) == said


def test_scenario_15_leaver_keeps_connection_with_warning(
    admin: Seat, fakes: FakeProviders
) -> None:
    connect(admin, fakes)
    other = seat("alpha", role="admin", email="second@alpha.example.test")
    with with_tenant(admin.tenant):
        Membership.objects.filter(user=admin.user).update(status=Membership.Status.DISABLED)
    body = other.client.get(other.url(PAGE)).content.decode()
    assert "님이 비활성입니다" in body and "받기·보내기는 계속됩니다" in body
    assert f'aria-label="{HELP.mail} 다시 연결"' in body
    assert line(other).status == "connected"
    body = go(other, fakes, {"action": "reconnect", "id": line(other).pk})
    assert said(f"다시 연결됨: {HELP.mail}") in body


def test_connect_page_needs_session_and_callback_has_no_tenant_path(admin: Seat) -> None:
    r = admin.client.get(CALLBACK, {"state": "x.y", "code": "c"})
    assert r.status_code == 302 and "reason=state_mismatch" in r["Location"]


def test_tokens_never_in_audit_logs_or_pages(
    admin: Seat, fakes: FakeProviders, caplog: pytest.LogCaptureFixture,
    django_capture_on_commit_callbacks: Callable[..., Any],
) -> None:  # fmt: skip
    from sandcorp_kit.audit.models import AuditEvent

    caplog.set_level("DEBUG")
    pages = [connect(admin, fakes), with_read(admin, fakes)]
    _invalidate(admin, fakes, django_capture_on_commit_callbacks)
    pages.append(go(admin, fakes, {"action": "reconnect", "id": line(admin).pk}))
    pages.append(admin.client.get(admin.url(FLOW)).content.decode())
    secrets = set(fakes.access) | set(fakes.refresh)
    assert secrets
    events = [repr((e.changes, e.meta)) for e in AuditEvent.objects.all()]
    assert events  # 연결·다시 연결은 감사에 남는다
    seen = "\n".join(pages + events + [caplog.text] + [str(m.body) for m in mail.outbox])
    assert not [s for s in secrets if s in seen]
