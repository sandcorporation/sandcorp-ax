"""연결 계정으로 답장(#106).

시나리오 6(같은 연결로 받은 건 → 같은 스레드)·7(전달로 받은 건 → 새 메일 + 이음 머리)·
10·11(다시 연결 필요 중 재시도, 다시 연결되면 이어 보냄, 8번째 「연결 끊김」)·
14(끊음 → 대기 답장 「연결 끊음」, 다시 보내기는 다른 보내는 곳으로만),
Graph 403 가름, 보낸 뒤 끊김, 반송 매칭. 알 수 없음 lookup(#107, 시나리오 13: 보낸편지함
하나·둘 이상·없음, 읽기 범위 없는 연결은 부르지 않음)과 검토 명령 `fake_reply timeout`.

공급자는 키트 가짜(`FakeServer` — 「가짜 메일함 보기」 `show` 가 있는 검토 환경 서버와 같은 것)이고
Outbox 는 워커 한 번(`worker.run_once`)씩, 시각은 `FixedClock` 으로 당긴다.
"""

from __future__ import annotations

import email
import email.policy
from collections.abc import Iterator
from email.message import EmailMessage
from io import StringIO
from typing import cast

import pytest
from django.core.management import call_command
from sandcorp_kit.core import worker
from sandcorp_kit.core.clock import FixedClock, clock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Outbox
from sandcorp_kit.core.outbox import RETRY_MINUTES
from sandcorp_kit.mailbox.fake_server import Control, FakeServer
from sandcorp_kit.mailbox.models import MailConnection
from sandcorp_kit.mailbox.outbound import use_network
from sandcorp_kit.mailbox.testing import RECORDED, FakeProviders

from accounts.testing import Seat, seat
from connector import replies
from connector.models import Write
from intake import mailbox_alert, mailbox_page
from intake.mail_settings import REPLY_TO_HINT
from intake.models import FlowDef, FlowSettings, MailHead, Message
from intake.tests.mailbox_kit import ASK, FLOW, HELP, INBOX, PAGE, SALES, go
from intake.tests.test_mailbox_in import CUSTOMER, KEY, T0, _flow, _heads, _linked, _poll, _put
from mailgate.models import FakeSent
from mailgate.reply import CUT_REASON, LOST

ANSWER = "견적서를 보내 드리겠습니다."


@pytest.fixture
def server() -> Iterator[FakeServer]:
    server = FakeServer(
        RECORDED, {"help": (HELP, "microsoft", ""), "sales": (SALES, "microsoft", "")}
    )
    with use_clock(FixedClock(T0)), use_network(server.fakes.network):
        for account in ("help", "sales"):
            server.fakes.put_folder(account, INBOX, "Inbox")
            server.fakes.put_folder(account, ASK, "문의")
        yield server


@pytest.fixture
def admin(db: None) -> Seat:
    return seat("alpha", role="admin")


def _ready(
    who: Seat, fakes: FakeProviders, *, forward: bool = False,
    headers: tuple[tuple[str, str], ...] = (),
) -> tuple[MailConnection, Message]:  # fmt: skip
    """받기·보내기 둘 다 연결 메일함인 업무에 건 하나. `forward` 면 그 건을 전달로 받은 건으로
    (자동 전달 머리처럼 References 가 있다)."""
    line = _linked(who, fakes)
    _flow(who, line)
    with with_tenant(who.tenant):
        FlowSettings.objects.filter(flow=KEY).update(reply_route="customer")
    _put(fakes, message_id="<q1@example.com>", headers=headers)
    assert _poll(who).cases == 1
    head = _heads(who)[0]
    with with_tenant(who.tenant):
        if forward:
            MailHead.objects.filter(pk=head.pk).update(
                route="forward", connection_id="", provider_id="", thread_id="",
                references="<q0@example.com>",
            )  # fmt: skip
        return line, Message.objects.get(paste=head.paste)


def _confirm(who: Seat, m: Message) -> None:
    form = {"action": "confirm", "f1": "김고객", "f2": CUSTOMER, "f4": ANSWER}
    assert who.client.post(who.url(f"m/{m.pk}/"), form).status_code == 303


def _work() -> None:
    worker.run_once("test")


def _write(who: Seat) -> Write:
    with with_tenant(who.tenant):
        return Write.objects.select_related("reply").get()


def _row(write: Write) -> Outbox:
    return Outbox.objects.filter(topic=replies.TOPIC, payload__write=write.pk).latest("created_at")


def _mime(fakes: FakeProviders, i: int = -1) -> EmailMessage:
    raw = fakes.sent[i].mime
    return email.message_from_bytes(raw, policy=email.policy.default)


def _page(who: Seat) -> str:
    return who.client.get(who.url(f"w/{KEY}/writes/")).content.decode()


def _tick(minutes: float) -> None:
    now = clock()
    assert isinstance(now, FixedClock)
    now.advance(minutes * 60)


def test_scenario_6_same_connection_replies_in_same_thread(admin: Seat, server: FakeServer) -> None:
    fakes = server.fakes
    line, m = _ready(admin, fakes, headers=(("References", "<q0@example.com>"),))
    received = fakes.folders[HELP][ASK].mails[0]
    _confirm(admin, m)
    write = _write(admin)
    assert (write.reply.route, write.reply.connection_id, write.reply.account) == (
        "customer", line.pk, HELP.mail,
    )  # fmt: skip
    assert not fakes.sent  # 웹 요청은 공급자를 부르지 않는다

    _work()
    sent = fakes.sent[0]
    assert sent.reply_to == received["id"]  # Graph `reply` — 받은 메시지에 답
    assert FakeSent.objects.count() == 0  # 우리 발송 길은 쓰지 않는다
    mime = _mime(fakes)
    assert mime["From"].addresses[0].addr_spec == HELP.mail and mime["To"] == CUSTOMER
    assert mime["In-Reply-To"] == "<q1@example.com>"
    assert mime["References"] == "<q0@example.com> <q1@example.com>"  # 받은 References + Message-ID
    assert mime["X-AX-Reply"] == str(write.pk)
    assert mime.get_content().strip() == ANSWER

    shown = cast(dict[str, dict[str, object]], server.show()["accounts"])["help"]
    out = cast(list[dict[str, object]], shown["sent"])
    assert [(h["message_id"], h["to"]) for h in out] == [
        (f"<{write.reply.message_id}>", [CUSTOMER])
    ]
    box = fakes.sentbox[HELP][0]
    assert box["conversationId"] == received["conversationId"]  # 같은 스레드
    assert _write(admin).status == "sent"
    assert f'보낸 계정 <span class="ax-mono">{HELP.mail} · Outlook</span>' in _page(admin)
    # 연결 계정으로 보내도 Reply-To 줄은 서비스 발송 주소일 때와 같은 말(#195)
    panel = admin.client.get(admin.url(FLOW)).content.decode()
    assert (
        f'<dt>보낸 계정</dt><dd><span class="ax-mono">{HELP.mail} · Outlook</span></dd>'
        f'<dt>답장 받는 주소</dt><dd><span class="ax-mono">{HELP.mail}</span>'
        f'<span class="sc-field-hint">{REPLY_TO_HINT}</span></dd>'
    ) in panel


def test_scenario_7_forwarded_case_is_new_mail_with_thread_headers(
    admin: Seat, server: FakeServer
) -> None:
    fakes = server.fakes
    _, m = _ready(admin, fakes, forward=True)
    received = fakes.folders[HELP][ASK].mails[0]
    _confirm(admin, m)
    _work()

    assert fakes.sent[0].reply_to is None  # 새 메일(`sendMail`)
    mime = _mime(fakes)
    assert (mime["In-Reply-To"], mime["References"]) == (
        "<q1@example.com>",
        "<q0@example.com> <q1@example.com>",
    )
    assert mime["Subject"] == "Re: 견적 문의"
    assert fakes.sentbox[HELP][0]["conversationId"] != received["conversationId"]
    assert _write(admin).status == "sent"


def test_scenarios_10_11_reconnect_needed_retries_then_resumes(
    admin: Seat, server: FakeServer
) -> None:
    fakes = server.fakes
    line, m = _ready(admin, fakes)
    _confirm(admin, m)
    fakes.tamper.update(send_status=403, graph_code="ErrorAccessDenied")  # 동의 철회
    _work()

    line.refresh_from_db()
    write = _write(admin)
    assert line.status == "needs_reconnect" and not fakes.sent
    assert (write.status, write.reply.reason, write.reply.rejected) == ("waiting", LOST, False)
    page = _page(admin)
    # 줄 제목이 받는 이, 작은 글씨는 이유만(#192)
    assert f"받는 이 </span>{CUSTOMER}</span>" in page
    assert f'<span class="ax-wrow-reason">{LOST} · ' in page
    # 아직 나가지 않은 줄은 「보낼 계정」, 나간 줄만 「보낸 계정」(#170)
    assert f'보낼 계정 <span class="ax-mono">{HELP.mail} · Outlook</span>' in page
    assert "보낸 계정" not in page

    _tick(RETRY_MINUTES[0])
    _work()  # 아직 끊김 — 공급자를 부르지 않고 다시 대기
    assert _write(admin).status == "waiting" and _row(write).attempts == 2

    with with_tenant(admin.tenant):  # 같은 계정으로 다시 연결
        MailConnection.objects.filter(pk=line.pk).update(status="connected", access_token="")
    _tick(RETRY_MINUTES[1])
    _work()
    write = _write(admin)
    assert (write.status, write.reply.reason) == ("sent", "") and len(fakes.sent) == 1
    page = _page(admin)
    assert f'보낸 계정 <span class="ax-mono">{HELP.mail} · Outlook</span>' in page
    assert "보낼 계정" not in page
    # 확인한 때와 실제로 나간 때가 한 줄에(#196) — 오늘이면 시각만
    assert '확인 <span class="ax-mono">10:00</span>' in page
    assert '· 나감 <span class="ax-mono">10:06</span></span>' in page


def test_reply_sent_a_day_late_reads_both_days(admin: Seat, server: FakeServer) -> None:
    """끊김으로 하루 넘게 대기하다 나간 답장 — 확인한 날짜·시각과 나간 시각이 함께 보이고, 줄
    제목(동작 뒤 초점 자리)의 설명에 그 줄이 들어간다(#196)."""
    fakes = server.fakes
    line, m = _ready(admin, fakes)
    _confirm(admin, m)
    fakes.tamper.update(send_status=403, graph_code="ErrorAccessDenied")
    _work()
    with with_tenant(admin.tenant):
        MailConnection.objects.filter(pk=line.pk).update(status="connected", access_token="")
    _tick(24 * 60 + 1)
    _work()
    write = _write(admin)
    assert write.status == "sent"
    page = _page(admin)
    at = f"w-{write.message_id}-at"
    assert f'tabindex="-1" aria-describedby="{at}"' in page
    meta = f'<span class="ax-wrow-meta" id="{at}">확인 <span class="ax-mono">12월 10일 10:00</span>'
    assert meta in page
    assert '· 나감 <span class="ax-mono">10:01</span></span>' in page


def test_reconnect_success_sends_waiting_reply_right_away(admin: Seat, server: FakeServer) -> None:
    fakes = server.fakes
    line, m = _ready(admin, fakes)
    _confirm(admin, m)
    fakes.tamper.update(send_status=403, graph_code="ErrorAccessDenied")  # 동의 철회
    _work()
    assert _write(admin).reply.reason == LOST and _row(_write(admin)).due_at > clock().now()
    fakes.tamper.clear()

    body = go(admin, fakes, {"action": "reconnect", "id": line.pk})  # 화면에서 다시 연결
    assert f'<strong id="mb-note-t">다시 연결됨: {HELP.mail}</strong>' in body
    assert _row(_write(admin)).due_at == clock().now()
    _work()  # 시각을 당기지 않는다 — 다음 재시도(최대 720분)를 기다리지 않는다
    write = _write(admin)
    assert (write.status, write.reply.reason) == ("sent", "") and len(fakes.sent) == 1


def test_hasten_leaves_leased_other_connection_and_other_tenant_rows(
    admin: Seat, server: FakeServer
) -> None:
    line, m = _ready(admin, server.fakes)
    _confirm(admin, m)
    server.fakes.tamper.update(send_status=403, graph_code="ErrorAccessDenied")
    _work()
    row = _row(_write(admin))
    later = row.due_at
    assert later > clock().now()

    other = seat("beta", role="admin")
    with with_tenant(other.tenant):  # 다른 테넌트 문맥 — 같은 연결 id 라도 당기지 않는다
        assert replies.hasten(line.pk) == 0
    with with_tenant(admin.tenant):
        assert replies.hasten("other-connection") == 0  # 다른 연결
        Outbox.objects.filter(pk=row.pk).update(locked_until=clock().now())  # 임대 중
        assert replies.hasten(line.pk) == 0
    row.refresh_from_db()
    assert row.due_at == later

    Outbox.objects.filter(pk=row.pk).update(locked_until=None)
    with with_tenant(admin.tenant):
        assert replies.hasten(line.pk) == 1
    row.refresh_from_db()
    assert row.due_at == clock().now()


def test_reconnect_needed_eighth_failure_is_dead_lost(admin: Seat, server: FakeServer) -> None:
    fakes = server.fakes
    line, m = _ready(admin, fakes)
    with with_tenant(admin.tenant):
        MailConnection.objects.filter(pk=line.pk).update(status="needs_reconnect")
    _confirm(admin, m)
    for minutes in (0, *RETRY_MINUTES):
        _tick(minutes)
        _work()
    write = _write(admin)
    assert (write.status, write.reply.reason, write.reply.rejected) == ("failed", LOST, False)
    assert _row(write).status == "dead" and not fakes.sent


def test_scenario_14_disconnect_rejects_waiting_reply_resend_elsewhere_only(
    admin: Seat, server: FakeServer
) -> None:
    fakes = server.fakes
    line, m = _ready(admin, fakes)
    _confirm(admin, m)
    r = admin.client.post(admin.url(PAGE), {"action": "disconnect", "id": line.pk})
    assert r.status_code == 303
    write = _write(admin)
    assert (write.status, write.reply.reason, write.reply.rejected) == ("failed", CUT_REASON, True)
    _work()  # 남은 Outbox 행은 손대지 않고 끝난다
    assert _write(admin).status == "failed" and not fakes.sent
    page = _page(admin)
    assert "답장 다시 보내기" in page

    # 같은 연결로는 거부 — 끊기는 보내는 곳을 서비스 발송 주소로 되돌리지만, 그 전 설정이라면
    with with_tenant(admin.tenant):
        FlowSettings.objects.filter(flow=KEY).update(reply_route="customer", mailbox_id=line.pk)
    r = admin.client.post(admin.url(f"m/{m.pk}/"), {"action": "reply_resend"})
    assert "보내는 곳을 바꾼 뒤" in r.content.decode()
    assert _write(admin).status == "failed"

    with with_tenant(admin.tenant):  # 보내는 곳을 서비스 발송 주소로 바꾼 뒤
        FlowSettings.objects.filter(flow=KEY).update(reply_route="ours", mailbox_id="")
    admin.client.post(admin.url(f"m/{m.pk}/"), {"action": "reply_resend"})
    write = _write(admin)
    assert (write.status, write.reply.edition, write.reply.route) == ("waiting", 2, "ours")
    _work()
    assert _write(admin).status == "sent" and FakeSent.objects.count() == 1


def test_waiting_replies_counted_on_card_cut_dialog_and_alert(
    admin: Seat, server: FakeServer
) -> None:
    """끊김 카드·끊기 확인 창·다시 연결 메일이 그 연결로 나갈 대기 답장 수를 적고(0통이면 그 문장
    없음), 1통 이상이면 답장 상태 화면으로 잇는다(#204)."""
    fakes = server.fakes
    line, m = _ready(admin, fakes)
    writes = admin.url(f"w/{KEY}/writes/")

    def counted() -> tuple[str, str]:
        with with_tenant(admin.tenant):
            body = mailbox_alert._body(admin.tenant, line, "invalid_grant", fix=True, see=True)
        return admin.client.get(admin.url(PAGE)).content.decode(), body

    page, body = counted()  # 0통
    assert "대기 답장" not in page and "대기 답장" not in body
    assert "되돌릴 수 없습니다" in page and "받기가 멈춥니다." in body

    _confirm(admin, m)  # 1통
    page, body = counted()
    one = '대기 답장 <span class="ax-mono">1</span>통'
    link = f'<a class="ax-link" href="{writes}"><span>{one}</span></a>'
    assert f"<p>{link}은 보내지 않고 실패로 남깁니다.</p>" in page
    assert "대기 답장 1통을 보내지 않습니다." in body
    assert f": https://ax.example.test{writes}" in body and "답장 상태 · " in body

    _put(fakes, message_id="<q2@example.com>")
    assert _poll(admin).cases == 1
    with with_tenant(admin.tenant):
        second = Message.objects.exclude(pk=m.pk).get()
        MailConnection.objects.filter(pk=line.pk).update(
            status="needs_reconnect", reason="invalid_grant", reason_at=T0
        )
    _confirm(admin, second)  # 여러 통 — 끊긴 동안 확인한 것도 대기
    page, _ = counted()
    many = link.replace(">1<", ">2<")
    assert f"받기가 멈췄습니다. {many}은 다시 연결될 때까지 보내지 않습니다." in page
    assert f"<p>{many}은 보내지 않고 실패로 남깁니다.</p>" in page
    with with_tenant(admin.tenant):
        assert mailbox_page.waiting(line.pk, can_see=False) == mailbox_page.Waiting(2)
        assert replies.cut(line.pk) == 2  # 끊기가 실패로 옮기는 수와 같다
    page, _ = counted()
    assert "대기 답장" not in page


def test_cut_resend_needs_connection_when_flow_only_allows_customer(
    admin: Seat, server: FakeServer
) -> None:
    fakes = server.fakes
    line, m = _ready(admin, fakes)
    with with_tenant(admin.tenant):  # 보내기는 연결 메일함만 허용 — 끊어도 우리 발송으로 못 돌린다
        FlowDef.objects.filter(key=KEY).update(outlets=["customer"])
    _confirm(admin, m)
    r = admin.client.post(admin.url(PAGE), {"action": "disconnect", "id": line.pk})
    assert r.status_code == 303
    with with_tenant(admin.tenant):
        s = FlowSettings.objects.get(flow=KEY)
    assert (s.reply_route, s.mailbox_id) == ("customer", "")

    r = admin.client.post(admin.url(f"m/{m.pk}/"), {"action": "reply_resend"})
    assert r.status_code == 409 and "보내는 곳 메일함 연결이 필요합니다" in r.content.decode()
    write = _write(admin)
    assert (write.status, write.reply.edition, write.reply.reason) == ("failed", 1, CUT_REASON)
    assert not fakes.sent


def test_handler_on_disconnected_connection_rejects_cut(admin: Seat, server: FakeServer) -> None:
    fakes = server.fakes
    line, m = _ready(admin, fakes)
    _confirm(admin, m)
    with with_tenant(admin.tenant):
        MailConnection.objects.filter(pk=line.pk).update(status="disconnected")
    _work()
    write = _write(admin)
    assert (write.status, write.reply.reason, write.reply.rejected) == ("failed", CUT_REASON, True)
    assert not fakes.sent


def test_send_as_denied_rejects_only_this_call(admin: Seat, server: FakeServer) -> None:
    fakes = server.fakes
    line, m = _ready(admin, fakes)
    _confirm(admin, m)
    fakes.tamper.update(send_status=403, graph_code="ErrorSendAsDenied")
    _work()

    line.refresh_from_db()
    write = _write(admin)
    assert line.status == "connected"  # 다시 연결 아님 — 이 호출만 거부
    assert (write.status, write.reply.rejected) == ("failed", True)
    assert "HTTP 403" in write.reply.reason
    page = _page(admin)
    assert f"받는 이 </span>{CUSTOMER}</span>" in page and write.reply.reason in page


def test_send_lost_after_request_is_unknown_not_resent(admin: Seat, server: FakeServer) -> None:
    fakes = server.fakes
    _, m = _ready(admin, fakes)
    _confirm(admin, m)
    fakes.tamper["send_reply_lost"] = True
    _work()
    write = _write(admin)
    assert write.status == "unknown" and len(fakes.sent) == 1
    assert _row(write).status == "unknown"


def test_graph_bounce_matches_by_recipient_thread_and_hour(admin: Seat, server: FakeServer) -> None:
    fakes = server.fakes
    _, m = _ready(admin, fakes)
    _confirm(admin, m)
    _work()
    assert _write(admin).status == "sent"

    _tick(30)  # Graph 가 Message-ID 를 바꿨다 — 머리 + 보낸 시각 ±1시간으로
    fakes.put_dsn(
        "help", INBOX, received_at=clock().now(), original_message_id="<graph-made@example.com>",
        original_to=(CUSTOMER,), failed=(CUSTOMER,), original_in_reply_to="<q1@example.com>",
    )  # fmt: skip
    assert _poll(admin).bounced == 1
    assert _write(admin).status == "bounced"


def test_graph_bounce_matches_mixed_case_recipient(admin: Seat, server: FakeServer) -> None:
    fakes = server.fakes
    _, m = _ready(admin, fakes)
    form = {"action": "confirm", "f1": "김고객", "f2": "Customer@Example.com", "f4": ANSWER}
    assert admin.client.post(admin.url(f"m/{m.pk}/"), form).status_code == 303
    _work()
    assert _write(admin).reply.to == "Customer@Example.com"

    _tick(30)  # 반송 보고의 주소는 소문자 — 대소문자 무시로 맞춘다
    fakes.put_dsn(
        "help", INBOX, received_at=clock().now(), original_message_id="<graph-made@example.com>",
        original_to=(CUSTOMER,), failed=(CUSTOMER,), original_in_reply_to="<q1@example.com>",
    )  # fmt: skip
    assert _poll(admin).bounced == 1
    assert _write(admin).status == "bounced"


# ── 알 수 없음 lookup(#107, 시나리오 13) ──


def _lost(who: Seat, fakes: FakeProviders, *, recorded: bool = True) -> Write:
    """연결로 보낸 답장이 알 수 없음이 되게. `recorded` 면 공급자는 보냈다(보낸편지함에 있다),
    아니면 요청을 받고 끊겨 보내지 않았다(키트 `fake-timeout` 과 같은 것)."""
    _, m = _ready(who, fakes)
    _confirm(who, m)
    fakes.tamper["send_reply_lost" if recorded else "send_fail"] = True
    _work()
    write = _write(who)
    assert write.status == "unknown" and len(fakes.sent) == int(recorded)
    _tick(10)
    return write


def test_unknown_lookup_one_sent_mail_is_sent(admin: Seat, server: FakeServer) -> None:
    _lost(admin, server.fakes)
    assert replies.look_unknown() == 1
    assert _write(admin).status == "sent"


def test_unknown_lookup_two_matches_stays_unknown(admin: Seat, server: FakeServer) -> None:
    fakes = server.fakes
    _lost(admin, fakes)
    fakes.put_sent(
        "help", message_id="<other@example.com>", sent_at=clock().now(), to=(CUSTOMER,),
        in_reply_to="<q1@example.com>",
    )  # fmt: skip
    assert replies.look_unknown() == 1
    write = _write(admin)
    assert write.status == "unknown" and write.reply.looked_at == clock().now()


def test_unknown_lookup_none_stays_unknown(admin: Seat, server: FakeServer) -> None:
    fakes = server.fakes
    _lost(admin, fakes, recorded=False)
    assert replies.look_unknown() == 1
    assert _write(admin).status == "unknown" and fakes.sent == []


def test_unknown_lookup_without_message_id_uses_conversation(
    admin: Seat, server: FakeServer
) -> None:
    _lost(admin, server.fakes)
    with with_tenant(admin.tenant):  # 답한 메일의 Message-ID 를 모른다 — 대화(thread_id)로 찾는다
        MailHead.objects.update(message_id="")
        assert MailHead.objects.get().thread_id
    assert replies.look_unknown() == 1
    assert _write(admin).status == "sent"


def test_unknown_lookup_without_message_id_or_thread_never_looks(
    admin: Seat, server: FakeServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    _lost(admin, server.fakes)
    with with_tenant(admin.tenant):
        MailHead.objects.update(message_id="", thread_id="")
    called: list[object] = []
    monkeypatch.setattr("sandcorp_kit.mailbox.service.find_sent", lambda *a, **k: called.append(a))
    assert replies.look_unknown() == 1
    assert called == [] and _write(admin).status == "unknown"


def test_unreadable_connection_never_looks_then_admin_decides(
    admin: Seat, server: FakeServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    fakes = server.fakes
    _lost(admin, fakes, recorded=False)
    with with_tenant(admin.tenant):  # 보내기만 허락한 연결(Gmail 과 같다)
        MailConnection.objects.update(scopes=["offline_access", "User.Read", "Mail.Send"])
    called: list[object] = []
    monkeypatch.setattr("sandcorp_kit.mailbox.service.find_sent", lambda *a, **k: called.append(a))

    assert replies.look_unknown() == 1
    assert called == [] and _write(admin).status == "unknown"
    assert "직접 보냄 표시" not in _page(admin)
    _tick(24 * 60)
    assert replies.look_unknown() == 1 and called == []
    page = _page(admin)
    assert "직접 보냄 표시" in page and "답장 다시 보내기" in page


def test_review_command_timeout_makes_next_send_unknown(
    admin: Seat, server: FakeServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    def call(_: Control, method: str, path: str, payload: object = None) -> dict[str, object]:
        answer = server._control(method, path, b"{}")  # 제어 끝점을 HTTP 없이 같은 서버에
        assert answer.status == 200
        return {}

    monkeypatch.setattr(Control, "call", call)
    _, m = _ready(admin, server.fakes)
    _confirm(admin, m)
    out = StringIO()
    call_command("fake_reply", "timeout", "--server", "http://fake.example.test", stdout=out)
    assert out.getvalue() == "timeout armed\n"
    _work()
    assert _write(admin).status == "unknown" and server.fakes.sent == []
