"""연결 메일함(Outlook) 받기(#105): 시나리오 5·8·9·12, 고르지 않은 폴더·건 기준 밖 메일은 본문을
읽지 않음, 반송 판정이 거름보다 먼저, 「받는 곳 바뀜」, 중복, 테넌트 격리.

공급자는 키트 가짜(`FakeProviders`, `use_network`)이고 시각은 `FixedClock` 으로 당긴다. 연결 줄은
허락 화면을 거치지 않고 둔다 — 가짜 공급자에 갱신 토큰을 심어 키트가 접근 토큰을 받게 한다.
"""

from __future__ import annotations

import itertools
import re
import urllib.parse
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from io import StringIO

import pytest
from django.core.management import call_command
from sandcorp_kit.core.clock import FixedClock, clock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.jobs import registry
from sandcorp_kit.mailbox.models import MailConnection
from sandcorp_kit.mailbox.outbound import use_network
from sandcorp_kit.mailbox.provider import MessageHead
from sandcorp_kit.mailbox.testing import RECORDED, FakeProviders

from accounts.testing import Seat, seat
from connector.models import ReplyMail, Write
from intake import mail_in, mail_settings, mailbox_in, mailbox_link
from intake.mailbox_in import Polled
from intake.models import FlowDef, FlowSettings, MailboxAlert, MailHead, Message
from intake.tests.mailbox_kit import ASK, HELP, INBOX, PAGE, SALES
from mailgate import inbound
from mailgate.models import BlockedAddress, FilteredMail
from mailgate.service import InboundMail
from mailgate.triage import Reason

T0 = datetime(2026, 12, 10, 1, 0, tzinfo=UTC)
KEY = "ask"
CUSTOMER = "customer@example.com"
FIELDS = [
    {"id": "f1", "name": "고객 이름", "type": "short"},
    {"id": "f2", "name": "고객 메일", "type": "short"},
    {"id": "f4", "name": "답장 초안", "type": "long"},
]
_SEQ = itertools.count(1)
_READ = re.compile(r"/v1\.0/me/messages/([^/?]+)\?")


@pytest.fixture
def fakes() -> Iterator[FakeProviders]:
    fakes = FakeProviders(RECORDED, {"help": HELP, "sales": SALES})
    with use_clock(FixedClock(T0)), use_network(fakes.network):
        for account in ("help", "sales"):
            fakes.put_folder(account, INBOX, "Inbox")
            fakes.put_folder(account, ASK, "문의")
        yield fakes


@pytest.fixture
def admin(db: None) -> Seat:
    return seat("alpha", role="admin")


def _linked(who: Seat, fakes: FakeProviders, account: str = "help") -> MailConnection:
    """받기 범위가 있는 Outlook 연결 줄 — 가짜 공급자가 이 갱신 토큰을 안다."""
    found = fakes.accounts[account]
    token = f"rt-{account}-{who.tenant.slug}"
    fakes.refresh[token] = found
    with with_tenant(who.tenant):
        return MailConnection.objects.create(
            provider="microsoft", address=found.mail, account_id=found.account_id,
            live_account_key=f"microsoft:{found.account_id}", refresh_token=token,
            scopes=["offline_access", "User.Read", "Mail.Send", "Mail.Read"],
            connected_by=str(who.user.pk), connected_at=clock().now(),
        )  # fmt: skip


def _flow(who: Seat, line: MailConnection, folder: str = ASK, **kw: object) -> None:
    with with_tenant(who.tenant):
        FlowDef.objects.create(
            key=KEY, name="문의 응대", source="mail", target="mail_reply", fields=FIELDS,
            inlets=["forward", "mailbox"], outlets=["ours", "customer"],
        )  # fmt: skip
        FlowSettings.objects.create(
            flow=KEY, enabled=True, inquiry_address=line.address, mail_route="mailbox",
            reply_route="ours", mailbox_id=line.pk, mailbox_folder_id=folder,
            mailbox_folder_name="Inbox" if folder == INBOX else "문의", **kw,
        )  # fmt: skip


def _tick(seconds: float) -> None:
    clock_now = clock()
    assert isinstance(clock_now, FixedClock)
    clock_now.advance(seconds)


def _put(fakes: FakeProviders, folder: str = ASK, account: str = "help", **mail: object) -> str:
    mail = {
        "message_id": f"<m{next(_SEQ)}@example.com>",
        "received_at": clock().now(),
        "sender": CUSTOMER,
        "to": (fakes.accounts[account].mail,),
        "in_reply_to": None,
        "subject": "견적 문의",
        "body": "상토 20포 견적 부탁드립니다.",
    } | mail
    return fakes.put_mail(account, folder, **mail)  # type: ignore[arg-type]


def _poll(who: Seat) -> Polled:
    with with_tenant(who.tenant):
        return mailbox_in.poll()


def _heads(who: Seat) -> list[MailHead]:
    with with_tenant(who.tenant):
        return list(MailHead.objects.select_related("paste").order_by("received_at", "pk"))


def _filtered(who: Seat) -> list[str]:
    with with_tenant(who.tenant):
        return list(FilteredMail.objects.values_list("reason", flat=True))


def _read(fakes: FakeProviders) -> set[str]:
    """본문을 읽은(`messages/{id}`) 공급자 id."""
    found = (_READ.search(r.target) for r in fakes.calls)
    return {urllib.parse.unquote(m.group(1)) for m in found if m}


def test_poll_job_runs_every_two_minutes() -> None:
    job = registry.get("intake.mailbox_poll")
    assert job is not None and (job.cron_text, job.scope) == ("*/2 * * * *", "tenant")


def test_scenario_5_chosen_folder_mail_is_a_case_others_not_read(
    admin: Seat, fakes: FakeProviders
) -> None:
    line = _linked(admin, fakes)
    _flow(admin, line)
    asked = _put(fakes, message_id="<q1@example.com>", conversation_id="conv-1")
    other_folder = _put(fakes, INBOX)
    not_ours = _put(fakes, to=("other@example.com",))
    loop = _put(fakes, sender=HELP.mail)

    done = _poll(admin)

    assert (done.cases, done.skipped, done.filtered) == (1, 1, 1)
    [head] = _heads(admin)
    assert (head.route, head.connection_id, head.provider_id, head.thread_id) == (
        "mailbox", line.pk, asked, "conv-1",
    )  # fmt: skip
    assert (head.message_id, head.sender, head.subject) == ("q1@example.com", CUSTOMER, "견적 문의")
    assert "상토 20포 견적 부탁드립니다." in head.paste.text
    assert _filtered(admin) == [Reason.LOOP]
    assert _read(fakes) == {asked}  # 고르지 않은 폴더·건 기준 밖·루프는 본문을 읽지 않는다
    assert other_folder and not_ours and loop

    assert _poll(admin).cases == 0  # 시작점을 썼다 — 같은 메일을 다시 받지 않는다
    _put(fakes, message_id="<q1@example.com>")  # 같은 Message-ID, 다른 공급자 id
    assert (_poll(admin).duplicate, len(_heads(admin))) == (1, 1)


def test_delivered_to_counts_and_our_reply_marker_is_a_loop(
    admin: Seat, fakes: FakeProviders
) -> None:
    line = _linked(admin, fakes)
    _flow(admin, line)
    delivered = _put(
        fakes, to=("team@example.com",), sender_name="김고객",
        headers=(("Delivered-To", HELP.mail), ("References", "<q0@example.com>")),
    )  # fmt: skip
    marked = _put(fakes, sender="partner@example.com", headers=(("X-AX-Reply", "17"),))
    nowhere = _put(fakes, to=("team@example.com",), headers=(("Delivered-To", "x@example.com"),))

    done = _poll(admin)

    assert (done.cases, done.skipped, done.filtered) == (1, 1, 1)
    [head] = _heads(admin)
    assert (head.provider_id, head.sender_name, head.references) == (
        delivered, "김고객", "<q0@example.com>",
    )  # fmt: skip
    assert _filtered(admin) == [Reason.LOOP]  # 우리 답장 표시 머리
    assert _read(fakes) == {delivered} and marked and nowhere


def test_truncated_headers_use_what_is_there() -> None:
    head = MessageHead(
        id="p1", message_id="<q1@example.com>", conversation_id="c", sender=CUSTOMER,
        to=(HELP.mail,), in_reply_to="<q0@example.com>", received_at=T0,
        headers=(("Received", "a"), ("Received", "b")), headers_truncated=True,
    )  # fmt: skip
    got = mailbox_in._mail(head)
    assert got.header("Message-ID") == "<q1@example.com>"
    assert got.header("In-Reply-To") == "<q0@example.com>" and got.header("References") == ""
    assert [k for k, _ in got.headers] == ["Received", "Received", "Message-ID", "In-Reply-To"]


def test_same_provider_message_is_one_case_even_when_cursor_not_acked(
    admin: Seat, fakes: FakeProviders
) -> None:
    line = _linked(admin, fakes)
    _flow(admin, line)
    _put(fakes, message_id="")  # Message-ID 없음 — 공급자 id 가 중복을 막는다
    assert _poll(admin).cases == 1
    with with_tenant(admin.tenant):  # 시작점을 잃었다 — 같은 메일을 처음부터 다시 받는다
        MailConnection.objects.filter(pk=line.pk).update(cursors={ASK: {"since": T0.isoformat()}})
    assert _poll(admin).duplicate == 1 and len(_heads(admin)) == 1


def _reply(who: Seat, head: MailHead, mid: str) -> Write:
    """그 건에 보낸 답장(보냄) — 반송 판정 대상."""
    with with_tenant(who.tenant):
        message = Message.objects.filter(paste=head.paste).get()
        write = Write.objects.create(message=message, target="mail_reply", status="sent")
        ReplyMail.objects.create(
            write=write, to=CUSTOMER, subject="RE: 견적 문의", text="보내 드립니다.",
            message_id=mid, sent_at=clock().now(),
        )  # fmt: skip
        return write


def _status(who: Seat, write: Write) -> str:
    with with_tenant(who.tenant):
        return Write.objects.get(pk=write.pk).status


def test_scenario_9_bounce_is_judged_before_filter(admin: Seat, fakes: FakeProviders) -> None:
    line = _linked(admin, fakes)
    _flow(admin, line, INBOX, mailbox_inquiry_only=False)  # 거름까지 가면 건이 될 꼴
    _put(fakes, INBOX, message_id="<q1@example.com>")
    _poll(admin)
    write = _reply(admin, _heads(admin)[0], "r1@ax.example.com")

    _tick(60)
    dsn = fakes.put_dsn(
        "help", INBOX, received_at=clock().now(), original_message_id="<r1@ax.example.com>",
        original_to=(CUSTOMER,), failed=(CUSTOMER,), original_in_reply_to="<q1@example.com>",
    )  # fmt: skip
    done = _poll(admin)

    assert (done.bounced, done.cases, done.filtered) == (1, 0, 0)
    assert _status(admin, write) == "bounced"
    assert _filtered(admin) == [] and len(_heads(admin)) == 1
    with with_tenant(admin.tenant):
        assert BlockedAddress.objects.filter(address=CUSTOMER, kind="bounce").exists()
    assert dsn not in _read(fakes)  # 보고는 원문(`$value`)만 — 건으로 읽지 않는다
    assert _poll(admin).bounced == 0  # 같은 보고는 한 번만


def test_bounce_without_our_message_id_matches_recipient_thread_and_hour(
    admin: Seat, fakes: FakeProviders
) -> None:
    line = _linked(admin, fakes)
    _flow(admin, line, INBOX)
    _put(fakes, INBOX, message_id="<q1@example.com>")
    _poll(admin)
    write = _reply(admin, _heads(admin)[0], "r1@ax.example.com")

    _tick(1800)
    for to in ("someone@example.net", CUSTOMER):  # 받는 이가 다르면 아니다
        fakes.put_dsn(
            "help", INBOX, received_at=clock().now(), original_to=(to,), failed=(to,),
            original_message_id="<graph-made@example.com>", original_in_reply_to="<q1@example.com>",
        )  # fmt: skip
        _tick(60)
    assert _poll(admin).bounced == 1 and _status(admin, write) == "bounced"

    _tick(2 * 3600)  # 보낸 지 1시간 넘은 보고는 받는 이·스레드가 맞아도 아니다
    with with_tenant(admin.tenant):
        Write.objects.filter(pk=write.pk).update(status="sent")
    fakes.put_dsn(
        "help", INBOX, received_at=clock().now(), original_message_id="<graph-made@example.com>",
        original_to=(CUSTOMER,), failed=(CUSTOMER,), original_in_reply_to="<q1@example.com>",
    )  # fmt: skip
    assert _poll(admin).bounced == 0 and _status(admin, write) == "sent"


def test_scenario_8_old_forward_address_is_filtered_route_changed(
    admin: Seat, fakes: FakeProviders
) -> None:
    line = _linked(admin, fakes)
    _flow(admin, line)
    with with_tenant(admin.tenant):
        old = inbound.issue(KEY).address  # forward 때 받던 주소(아직 전달이 온다)
    forwarded = InboundMail(
        message_id="<fwd1@example.com>", sender=CUSTOMER, sender_name="", to=(old,),
        subject="견적 문의", date=T0, text="본문", spf=True, envelope_from=HELP.mail,
    )  # fmt: skip
    mail_in.receive(forwarded)
    assert _heads(admin) == [] and _filtered(admin) == [Reason.ROUTE_CHANGED]
    with with_tenant(admin.tenant):
        d = FlowDef.objects.get(key=KEY)
        panel = mail_settings.panel(d, FlowSettings.current(KEY))
    assert panel.stale_forward == 1 and panel.filtered[0].reason == "받는 곳 바뀜"


def test_scenario_12_gap_refills_seven_days_and_warns(admin: Seat, fakes: FakeProviders) -> None:
    line = _linked(admin, fakes)
    _flow(admin, line)
    _poll(admin)  # 시작점을 연다
    _tick(8 * 86400)
    fakes.expire_delta("help", ASK)  # 끊긴 사이 시작점이 만료됐다
    lost = _put(fakes, received_at=T0 + timedelta(hours=12))  # 7일보다 앞
    kept = _put(fakes, received_at=clock().now() - timedelta(days=1))

    assert _poll(admin).cases == 1
    assert [h.provider_id for h in _heads(admin)] == [kept] and lost not in _read(fakes)
    with with_tenant(admin.tenant):
        assert mailbox_link.find(line.pk).gap_days == 8  # type: ignore[union-attr]
    body = admin.client.get(admin.url(PAGE)).content.decode()
    assert "8일 끊겨 일부 메일을 못 받았을 수 있습니다" in body


def test_gap_days_ignore_a_break_older_than_the_last_receive(
    admin: Seat, fakes: FakeProviders
) -> None:
    """옛 끊김 기록(다시 연결해 그 뒤에 받았다)은 다음 틈의 날수에 넣지 않는다(#148-38)."""
    line = _linked(admin, fakes)
    _flow(admin, line)
    _poll(admin)
    with with_tenant(admin.tenant):
        MailboxAlert.objects.create(
            connection_id=line.pk, reason="invalid_grant", at=T0 - timedelta(days=40), mailed=True
        )
    _tick(86400)
    _poll(admin)  # 옛 끊김 뒤에도 받았다
    _tick(8 * 86400)
    fakes.expire_delta("help", ASK)
    _poll(admin)
    with with_tenant(admin.tenant):
        assert mailbox_link.find(line.pk).gap_days == 8  # type: ignore[union-attr]


def test_gap_days_match_broken_card_days_before_and_after_reconnect(
    admin: Seat, fakes: FakeProviders
) -> None:
    """같은 끊김의 날 수는 다시 연결 전(카드 「…부터(N일 지남)」)과 뒤(「N일 끊겨」)가 같은
    시작점(끊긴 때)·같은 셈(내림)이다 — 마지막 받기부터 올려 세면 하루가 더 생긴다(#169)."""
    line = _linked(admin, fakes)
    _flow(admin, line)
    _poll(admin)  # 마지막 받기 성공 T0
    _tick(2 * 3600)
    line.refresh_from_db()
    token = line.refresh_token
    fakes.refresh.pop(token)  # 공급자가 갱신 토큰을 거부한다 → 다시 연결 필요
    _poll(admin)
    line.refresh_from_db()
    assert line.status == "needs_reconnect"
    _tick(8 * 86400 + 22 * 3600)  # 끊긴 때부터 8일 22시간, 마지막 받기부터 9일
    body = admin.client.get(admin.url(PAGE)).content.decode()
    assert '부터(<span class="ax-mono">8</span>일 지남)' in body

    fakes.refresh[token] = fakes.accounts["help"]
    with with_tenant(admin.tenant):  # 같은 계정으로 다시 연결
        MailConnection.objects.filter(pk=line.pk).update(
            status="connected", reason="", reason_at=None
        )
    fakes.expire_delta("help", ASK)  # 끊긴 사이 시작점이 만료됐다
    _poll(admin)
    body = admin.client.get(admin.url(PAGE)).content.decode()
    assert "<strong>8일 끊겨 일부 메일을 못 받았을 수 있습니다</strong>" in body


def test_other_tenant_connection_mail_stays_in_its_tenant(
    admin: Seat, fakes: FakeProviders
) -> None:
    bravo = seat("bravo", role="admin")
    alpha_line, bravo_line = _linked(admin, fakes), _linked(bravo, fakes, "sales")
    _flow(admin, alpha_line)
    _flow(bravo, bravo_line)
    to_alpha = _put(fakes, message_id="<a@example.com>")
    to_bravo = _put(fakes, account="sales", message_id="<b@example.com>")

    out = StringIO()
    call_command("mailbox_poll", tenant=bravo.tenant.slug, stdout=out)  # 검토 환경 「조회 한 번」
    assert _poll(admin).cases == 1 and out.getvalue().startswith("cases=1 ")
    assert [h.provider_id for h in _heads(admin)] == [to_alpha]
    assert [h.provider_id for h in _heads(bravo)] == [to_bravo]

    with with_tenant(admin.tenant):  # 다른 테넌트의 연결 id 를 가리켜도 보이지 않는다
        FlowSettings.objects.update(mailbox_id=bravo_line.pk)
    _put(fakes, account="sales", message_id="<b2@example.com>")
    assert _poll(admin) == Polled()
    assert len(_heads(admin)) == 1 and len(_heads(bravo)) == 1
