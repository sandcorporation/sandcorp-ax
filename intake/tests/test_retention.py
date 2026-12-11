"""보관 기한(#93): 90일 지난 받은 메일·보낸 답장의 본문·주소를 비우고 상태·시각·원장은 남긴다.
90일 안 된 것은 그대로. 걸러낸 줄 7일. 키트 주기 작업으로 돈다(시각을 당긴다)."""

from __future__ import annotations

import ast
from datetime import datetime, timedelta

from sandcorp_kit.ai.models import AiRun
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.jobs import registry, runner
from sandcorp_kit.jobs.models import JobRun

from accounts.testing import Seat
from connector.models import ReplyMail, Write
from connector.tests.test_reply_failures import _sent
from connector.tests.test_reply_mail import _case
from intake import retention
from intake.models import Handoff, LedgerEntry, MailHead, Message, Paste
from intake.tests import test_mail_in
from intake.tests.test_mail_in import CUSTOMER, KEY, T0, _mail, _post
from mailgate.models import FilteredMail, ForwardingConfirmation

desk = test_mail_in.desk
DAY = timedelta(days=1)


def _run(who: Seat, at: datetime) -> dict[str, int]:
    """키트 주기 작업 한 회차를 `at` 에 돈다(테넌트마다 하위 행)."""
    with use_clock(FixedClock(at)):
        root = runner.run_now("intake.mail_retention", "test")
    assert root.status == "ok", root.error
    child = JobRun.objects.get(parent=root, tenant=who.tenant)
    out: dict[str, int] = ast.literal_eval(child.output)
    return out


def _later(who: Seat, message: Message, days: int) -> None:
    """두 번째 건이 `days` 일 뒤에 온 것으로 옮긴다(웹훅 시각은 T0 고정)."""
    with with_tenant(who.tenant):
        Paste.objects.filter(pk=message.paste_id).update(pasted_at=T0 + days * DAY)
        MailHead.objects.filter(paste_id=message.paste_id).update(received_at=T0 + days * DAY)


def test_job_is_registered_daily() -> None:
    job = registry.get("intake.mail_retention")
    assert job is not None and (job.scope, job.cron_text) == ("tenant", "30 3 * * *")


def test_old_mail_and_reply_lose_body_and_address_state_and_ledger_stay(
    desk: tuple[Seat, Seat],
) -> None:
    a, b = desk
    write = _sent(a)  # T0 에 받고 확인해 답장 보냄
    _case(a, subject="두 번째 문의", text="상토 5포", message_id="<second@example.com>")
    with with_tenant(a.tenant):  # 둘 다 T0 에 받아 ULID 순서가 무작위 — 글로 고른다
        newer = Message.objects.get(paste__text__contains="상토 5포")
    _later(a, newer, 30)
    _post(_mail(b))  # 다른 테넌트의 같은 시각 건
    with with_tenant(a.tenant):
        ledger = list(LedgerEntry.objects.values_list("pk", "action", "at", "actor"))
        FilteredMail.objects.create(flow=KEY, at=T0, reason="bulk", sender_hash="h")
        FilteredMail.objects.create(flow=KEY, at=T0 + 85 * DAY, reason="bulk", sender_hash="h")
        ForwardingConfirmation.objects.create(flow=KEY, at=T0, code="123")

    # 90일이 아직 안 됐다 — 본문·주소는 그대로(걸러낸 첫 줄만 7일이 지나 지운다).
    out = _run(a, T0 + 89 * DAY)
    assert out == {
        "pastes": 0, "heads": 0, "replies": 0, "filtered": 1, "confirmations": 0, "proposals": 0
    }  # fmt: skip
    with with_tenant(a.tenant):
        reply = ReplyMail.objects.get()
        assert (reply.to, reply.text) == (CUSTOMER, reply.text) and reply.text
        assert MailHead.objects.filter(sender=CUSTOMER).count() == 2

    out = _run(a, T0 + 91 * DAY)
    assert out == {
        "pastes": 1, "heads": 1, "replies": 1, "filtered": 0, "confirmations": 1, "proposals": 0
    }  # fmt: skip
    with with_tenant(a.tenant):
        old, new = Message.objects.order_by("paste__pasted_at")
        assert (old.text, old.paste.text, old.ai) == ("", "", {})
        assert set(old.draft) <= {"at", "kind"} and CUSTOMER not in str(old.draft)
        assert old.state == "confirmed" and old.decided_at is not None
        head = MailHead.objects.get(paste_id=old.paste_id)
        assert (head.sender, head.sender_name, head.to, head.subject, head.message_id) == (
            "",
            "",
            [],
            "",
            "",
        )
        assert head.sender_hash and head.dedupe and head.received_at == T0
        reply = ReplyMail.objects.select_related("write").get()
        assert (reply.to, reply.subject, reply.text, reply.reason) == ("", "", "", "")
        assert (reply.write.status, reply.sent_at, reply.edition) == ("sent", T0, 1)
        assert reply.write_id == write.pk and Write.objects.count() == 1
        assert list(LedgerEntry.objects.values_list("pk", "action", "at", "actor")) == ledger
        # 90일 안 된 두 번째 건은 그대로.
        assert new.text and "상토 5포" in new.paste.text and new.draft.get("text")
        assert MailHead.objects.get(paste_id=new.paste_id).sender == CUSTOMER
        assert list(FilteredMail.objects.values_list("at", flat=True)) == [T0 + 85 * DAY]
        assert not ForwardingConfirmation.objects.exists()
    with with_tenant(b.tenant):  # 다른 테넌트도 그 테넌트 회차에서 비운다(확인 전 건도)
        assert Paste.objects.get().text == ""
    with use_clock(FixedClock(T0 + 91 * DAY)):
        assert b.client.get(b.url(f"w/{KEY}/")).status_code == 200

    # 다시 돌아도 같은 결과, 비운 건의 화면도 열린다.
    assert _run(a, T0 + 92 * DAY) == {
        "pastes": 0, "heads": 0, "replies": 0, "filtered": 0, "confirmations": 0, "proposals": 0
    }  # fmt: skip
    with use_clock(FixedClock(T0 + 92 * DAY)):
        assert a.client.get(a.url(f"w/{KEY}/writes/")).status_code == 200
        assert a.client.get(a.url("report/")).status_code == 200
        assert a.client.get(a.url("settings/flow/")).status_code == 200


def test_old_ledger_lines_lose_field_values_and_ai_run_its_input_and_output(
    desk: tuple[Seat, Seat],
) -> None:
    """원장 줄은 남기되(줄·action·시각·actor) 칸 값 — 확인한 칸, AI 가 찾은 칸, 다시 보낸 주소 —
    과 그 건의 AI 실행 입력·출력은 비운다."""
    a, _ = desk
    write = _sent(a)
    A = LedgerEntry.Action
    with with_tenant(a.tenant):
        message = write.message
        run = AiRun.objects.create(
            purpose="intake.fields", provider="fake", model="fake", input_digest="d",
            input_ref=f"message:{message.pk}", input_text="상토 3포 보내 주세요",
            output={"json": {"customer": "홍길동"}}, status=AiRun.Status.OK,
        )  # fmt: skip
        on = {"at": T0, "actor_id": a.user.pk, "paste_id": message.paste_id, "message": message}
        found = {"run": run.pk, "status": "ok", "cost_usd": "0", "asked": ["customer"]}
        LedgerEntry.objects.create(
            action=A.AI_SUGGESTED, data={**found, "found": {"customer": "홍길동"}}, **on
        )
        LedgerEntry.objects.create(action=A.REPLY_RESENT, data={"edition": 1, "to": CUSTOMER}, **on)
        confirmed = LedgerEntry.objects.get(action=A.CONFIRMED).data
        assert set(confirmed) - retention.LEDGER_KEEP - {"handoffs"}  # 확인한 칸 값이 들어 있다
        lines = list(LedgerEntry.objects.values_list("pk", "action", "at", "actor"))

    _run(a, T0 + 91 * DAY)
    with with_tenant(a.tenant):
        assert list(LedgerEntry.objects.values_list("pk", "action", "at", "actor")) == lines
        kept = LedgerEntry.objects.get(action=A.CONFIRMED).data
        assert kept == {k: confirmed[k] for k in ("writes", "done", "via")} | {"handoffs": []}
        assert LedgerEntry.objects.get(action=A.AI_SUGGESTED).data == found
        assert LedgerEntry.objects.get(action=A.REPLY_RESENT).data == {"edition": 1}
        run.refresh_from_db()
        assert (run.input_text, run.output, run.status) == ("", None, AiRun.Status.OK)


def test_old_handoff_loses_customer_and_text_line_and_state_stay(desk: tuple[Seat, Seat]) -> None:
    """넘길 일 줄은 남기되(넘길 곳·까닭·시각·처리함) 고객·본문은 90일이 지나면 비운다."""
    a, _ = desk
    write = _sent(a)
    with with_tenant(a.tenant):
        h = Handoff.objects.create(
            message=write.message, at=T0, to="배송", customer="홍길동", text="상토 3포 보내 주세요",
            reason="배송 문의", done_at=T0 + DAY, done_by=a.user, customer_code="C1",
        )  # fmt: skip
        Message.objects.filter(pk=h.message_id).update(customer_code="C1")

    _run(a, T0 + 89 * DAY)
    with with_tenant(a.tenant):
        h.refresh_from_db()
        assert (h.customer, h.text) == ("홍길동", "상토 3포 보내 주세요")

    _run(a, T0 + 91 * DAY)
    with with_tenant(a.tenant):
        h.refresh_from_db()
        assert (h.customer, h.text) == ("", "")
        # 거래처 코드는 본문이 아니라 장부 키라 남는다.
        assert (h.customer_code, h.message.customer_code) == ("C1", "C1")
        assert (h.to, h.reason, h.at, h.done_at, h.done_by_id) == (
            "배송", "배송 문의", T0, T0 + DAY, a.user.pk
        )  # fmt: skip
        assert Handoff.objects.count() == 1
