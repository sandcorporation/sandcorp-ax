"""문의 답장 보내기(#91): 시나리오 6·7, 같은 확인 두 번에 메일 한 통, 우리 답장 루프 거름,
처리기 실패 갈래, 쓰기 CheckConstraint, 마이그레이션 롤백."""

from __future__ import annotations

from typing import Any

import pytest
from django.db import IntegrityError, connection, transaction
from django.db.migrations.loader import MigrationLoader
from sandcorp_kit.core import worker
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Outbox

from accounts.testing import Seat
from connector import replies
from connector.models import ReplyMail, Write
from intake.models import FlowSettings, MailHead, Message
from intake.tests import test_mail_in
from intake.tests.test_mail_in import (
    CUSTOMER,
    KEY,
    T0,
    _cases,
    _filtered,
    _inquiry,
    _mail,
    _post,
    _staff,
)
from mailgate import fake
from mailgate.models import FakeSent
from mailgate.service import SendRejected, SendUnavailable
from mailgate.triage import Reason

desk = test_mail_in.desk  # 시험 틀을 함께 쓴다
ANSWER = "견적서를 보내 드리겠습니다."


def _case(who: Seat, **mail: Any) -> Message:
    assert _post(_mail(who, **mail)) == 200
    return _cases(who)[-1]


def _confirm(who: Seat, m: Message, **values: str) -> int:
    form = {"action": "confirm", "f1": "김고객", "f2": CUSTOMER, "f3": "견적", "f4": ANSWER}
    with use_clock(FixedClock(T0)):
        return who.client.post(who.url(f"m/{m.pk}/"), form | values).status_code


def _work() -> None:
    with use_clock(FixedClock(T0)):
        worker.run_once("test")


def _write(who: Seat) -> Write:
    with with_tenant(who.tenant):
        return Write.objects.select_related("reply").get()


def test_scenario_6_confirm_sends_reply_with_four_headers(desk: tuple[Seat, Seat]) -> None:
    a, _ = desk
    m = _case(a, from_name="김고객")
    assert _confirm(a, m) == 303
    write = _write(a)
    assert (write.target, write.status, write.job_id) == ("mail_reply", "waiting", None)
    assert FakeSent.objects.count() == 0  # 웹 요청은 메일 서비스를 부르지 않는다
    page = a.client.get(a.url(f"w/{KEY}/writes/")).content.decode()
    assert "대기" in page and f"받는 이 </span>{CUSTOMER}</span>" in page
    assert (
        "1번 김고객 확인해 답장을 보낼 차례에 넣었습니다." in page
    )  # 「확인했습니다」가 아니다(#129)
    assert '<h1 id="w-h" class="sc-page-head-title">답장 상태</h1>' in page
    assert '<span class="sc-sidenav-label">답장 상태</span>' in page
    assert '보낼 계정 <span class="ax-mono">reply@example.test</span>' in page  # 아직 대기(#170)

    _work()
    sent = FakeSent.objects.get()
    with with_tenant(a.tenant):
        head = MailHead.objects.get()
    theirs = f"<{head.message_id}>"
    assert (sent.from_name, sent.from_addr, sent.to, sent.reply_to) == (
        a.tenant.name,
        "reply@example.test",
        CUSTOMER,
        _inquiry(a),
    )
    assert sent.subject == "Re: 견적 문의드립니다" and sent.text == ANSWER
    assert sent.headers == {
        "X-AX-Reply": str(write.pk),
        "In-Reply-To": theirs,
        "References": theirs,
    }
    write = _write(a)
    assert (write.status, sent.message_id) == ("sent", f"<{write.reply.message_id}>")
    page = a.client.get(a.url(f"w/{KEY}/writes/")).content.decode()
    assert "보냄" in page


def test_our_reply_coming_back_is_a_loop_and_customer_reply_links_case(
    desk: tuple[Seat, Seat],
) -> None:
    a, _ = desk
    first = _case(a)
    _confirm(a, first)
    _work()
    ours = FakeSent.objects.get().message_id
    # 우리 답장이 (X-AX-Reply 머리 없이) 받는 주소로 되돌아왔다 — Message-ID 로 루프.
    assert _post(_mail(a, message_id=ours)) == 200
    assert _filtered(a) == [Reason.LOOP]
    # 고객이 우리 답장에 단 재답장 — 새 건, 바로 앞 건 링크.
    assert _post(_mail(a, subject="Re: 견적 문의드립니다", in_reply_to=ours)) == 200
    with with_tenant(a.tenant):
        head = MailHead.objects.get(subject="Re: 견적 문의드립니다")
        assert head.previous is not None and head.previous.paste_id == first.paste_id


@pytest.mark.parametrize("value", ["", "not-an-address"])
def test_scenario_6_blank_customer_mail_is_field_error(desk: tuple[Seat, Seat], value: str) -> None:
    a, _ = desk
    m = _case(a)
    assert _confirm(a, m, f2=value) == 400
    with with_tenant(a.tenant):
        assert (Write.objects.count(), Message.objects.get().state) == (0, "pending")
    assert Outbox.objects.filter(topic=replies.TOPIC).count() == 0


@pytest.mark.parametrize(
    ("steps", "state"),
    [(("hold",), "held"), (("skip",), "skipped"), (("skip", "restore"), "pending")],
)
def test_scenario_7_hold_skip_restore_send_nothing(
    desk: tuple[Seat, Seat], steps: tuple[str, ...], state: str
) -> None:
    a, _ = desk
    m = _case(a)
    for step in steps:
        assert a.client.post(a.url(f"m/{m.pk}/"), {"action": step}).status_code == 303
    _work()
    with with_tenant(a.tenant):
        assert (Write.objects.count(), Message.objects.get().state) == (0, state)
    assert Outbox.objects.filter(topic=replies.TOPIC).count() == 0
    assert FakeSent.objects.count() == 0


def test_same_confirm_twice_sends_one_mail(desk: tuple[Seat, Seat]) -> None:
    a, _ = desk
    m = _case(a)
    assert (_confirm(a, m), _confirm(a, m)) == (303, 303)
    with with_tenant(m.tenant):
        replies.enqueue(Message.objects.get(pk=m.pk), _flow())  # 다시 불러도 그 줄
    _work()
    _work()
    assert FakeSent.objects.count() == 1
    assert Outbox.objects.filter(topic=replies.TOPIC).count() == 1


def _flow() -> Any:
    from intake import flows

    return flows.find(KEY)


def _send_failing(error: Exception) -> Any:
    def send(self: fake.FakeMailService, mail: Any) -> str:
        raise error

    return send


def test_unavailable_goes_back_to_waiting_rejected_is_failed_with_reason(
    desk: tuple[Seat, Seat], monkeypatch: pytest.MonkeyPatch
) -> None:
    a, b = desk
    _confirm(a, _case(a))
    _confirm(b, _case(b))
    monkeypatch.setattr(fake.FakeMailService, "send", _send_failing(SendUnavailable("잠시")))
    _work()
    assert (_write(a).status, _write(b).status) == ("waiting", "waiting")
    monkeypatch.setattr(fake.FakeMailService, "send", _send_failing(SendRejected("주소 거부")))
    with transaction.atomic():
        Outbox.objects.filter(topic=replies.TOPIC).update(due_at=T0)  # 재시도 시각 당기기
    _work()
    write = _write(a)
    assert (write.status, write.reply.reason) == ("failed", "주소 거부")
    page = a.client.get(a.url(f"w/{KEY}/writes/")).content.decode()
    assert "실패" in page and "주소 거부" in page


def test_unconnected_outlet_is_failed_not_sent(desk: tuple[Seat, Seat]) -> None:
    a, _ = desk
    with with_tenant(a.tenant):
        mine = FlowSettings.current(KEY)
        mine.reply_route = "customer"
        mine.save()
    _confirm(a, _case(a))
    _work()
    assert (_write(a).status, FakeSent.objects.count()) == ("failed", 0)


def test_excel_write_needs_job(desk: tuple[Seat, Seat]) -> None:
    a, _ = desk
    m = _case(a)
    with with_tenant(a.tenant), pytest.raises(IntegrityError), transaction.atomic():
        Write.objects.create(message_id=m.pk, target=Write.Target.EXCEL)


def _columns(table: str) -> set[str]:
    with connection.cursor() as c:
        return {col.name for col in connection.introspection.get_table_description(c, table)}


def test_migration_rolls_back_and_forward(desk: tuple[Seat, Seat]) -> None:
    """0005(보내는 곳)만 오간다. `migrate` 로 0004 까지 되돌리면 뒤 판과 0005 에 기대는
    다른 앱 판까지 따라가 마이그레이션이 늘 때마다 CPU 한도를 넘는다."""
    loader = MigrationLoader(connection)
    migration = loader.get_migration("connector", "0005_reply_outlet")
    before = loader.project_state(("connector", "0005_reply_outlet"), at_end=False)
    with connection.schema_editor() as editor:
        migration.unapply(before.clone(), editor)
    assert not {"route", "connection_id", "account"} & _columns("connector_replymail")
    with connection.schema_editor() as editor:
        migration.apply(before.clone(), editor)
    assert {"route", "connection_id", "account"} <= _columns("connector_replymail")
    assert ReplyMail._base_manager.count() == 0


def test_manual_forward_row_title_is_customer_not_staff(desk: tuple[Seat, Seat]) -> None:
    """직원이 손으로 전달한 건의 답장 줄 제목은 실제 받는 이(고객) — 전달한 직원이 아니다(#192)."""
    a, _ = desk
    assert _post(_mail(a, "fwd", sender=_staff(a), from_name="직원")) == 200
    assert _confirm(a, _cases(a)[-1]) == 303
    page = a.client.get(a.url(f"w/{KEY}/writes/")).content.decode()
    assert f"받는 이 </span>{CUSTOMER}</span>" in page
    assert f"받는 이 </span>{_staff(a)}" not in page
    assert "고치기 전" not in page
