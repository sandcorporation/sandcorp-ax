"""답장 실패 길(#92): 시나리오 8(반송·수신 거부)·9(8번째 실패·Rejected·알 수 없음), 막힌 주소,
24시간 뒤 관리자만, 반송이 보냄 확인보다 먼저, 잠금 겹침, 하루 상한, 재큐 막음, 검토 명령."""

from __future__ import annotations

import ast
import json
import re
import threading
import time
from collections.abc import Iterator
from datetime import datetime, timedelta
from io import StringIO
from typing import Any

import pytest
from django.core.management import call_command
from django.db import connection, transaction
from sandcorp_kit.core import outbox, worker
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import Rejected
from sandcorp_kit.core.models import Outbox
from sandcorp_kit.jobs import registry, runner

from accounts.testing import Seat, seat
from connector import replies
from connector.models import Write
from connector.tests.test_reply_mail import _case, _confirm, _write
from intake.tests import test_mail_in
from intake.tests.test_mail_in import CUSTOMER, KEY, T0, _cases, _mail, _post
from mailgate import fake
from mailgate.models import BlockedAddress, FakeFault, FakeSent
from mailgate.reply import OutboxMoved

desk = test_mail_in.desk
NEW = "new@example.com"


def _work(at: datetime = T0) -> None:
    with use_clock(FixedClock(at)):
        worker.run_once("test")


def _look(at: datetime) -> dict[str, int]:
    """키트 주기 작업 `connector.look_unknown` 한 회차를 `at` 에 돈다(global)."""
    with use_clock(FixedClock(at)):
        run = runner.run_now("connector.look_unknown", "test")
    assert run.status == "ok", run.error
    out: dict[str, int] = ast.literal_eval(run.output)
    return out


def _sent(who: Seat, at: datetime = T0) -> Write:
    _confirm(who, _case(who))
    _work(at)
    write = _write(who)
    assert write.status == "sent"
    return write


def _delivery(mid: str, kind: str = "bounce", **event: Any) -> int:
    body = fake.delivery_body(kind, message_id=mid, address=CUSTOMER, **event)
    return _post(json.loads(body))


def _page(who: Seat, at: datetime = T0, query: str = "") -> str:
    with use_clock(FixedClock(at)):
        return who.client.get(who.url(f"w/{KEY}/writes/{query}")).content.decode()


def _act(who: Seat, write: Write, action: str, at: datetime = T0, **form: str) -> int:
    with use_clock(FixedClock(at)):
        url = who.url(f"m/{write.message_id}/")
        return who.client.post(url, {"action": action, **form}).status_code


def _rows(write: Write) -> list[tuple[str, str]]:
    found = Outbox.objects.filter(topic=replies.TOPIC, payload__write=write.pk)
    return list(found.order_by("idempotency_key").values_list("idempotency_key", "status"))


def _due() -> None:
    with transaction.atomic():
        Outbox.objects.filter(topic=replies.TOPIC, status="pending").update(due_at=T0)


# ── 시나리오 8: 반송·수신 거부 ──────────────────────────────────────────────────────────────


def test_scenario_8_bounce_blocks_address_and_resend_needs_fixed_address(
    desk: tuple[Seat, Seat],
) -> None:
    a, b = desk
    write = _sent(a)
    first = f"<{write.reply.message_id}>"
    assert _delivery(first, reason="550 사서함 없음") == 200
    write = _write(a)
    assert (write.status, write.reply.reason) == ("bounced", "550 사서함 없음")
    with with_tenant(a.tenant):
        assert BlockedAddress.objects.filter(address=CUSTOMER, kind="bounce").exists()
    with with_tenant(b.tenant):
        assert not BlockedAddress.objects.exists()  # 막힌 주소는 테넌트마다
    page = _page(a)
    assert "반송" in page and "550 사서함 없음" in page
    assert "주소 고쳐 다시 보내기" in page and "직접 보냄" in page

    # 막힌 주소로는 다시 보내지 않는다.
    assert _act(a, write, "reply_resend", to=CUSTOMER.upper()) == 409
    assert _act(a, write, "reply_resend", to="") == 409
    assert _write(a).status == "bounced" and len(_rows(write)) == 1

    assert _act(a, write, "reply_resend", to=NEW) == 303
    write = _write(a)
    assert (write.status, write.reply.edition, write.reply.to) == ("waiting", 2, NEW)
    page = _page(a)  # 알림은 줄 상태(대기)와 맞는다 — 「다시 보냈습니다」가 아니다(#129)
    assert "답장을 보낼 차례에 다시 넣었습니다." in page and "다시 보냈습니다" not in page
    # 줄 제목은 고친 주소, 고치기 전 주소는 작은 글씨로만(#192)
    assert f"받는 이 </span>{NEW}</span>" in page
    assert f'고치기 전 <span class="ax-mono">{CUSTOMER}</span>' in page
    assert _rows(write) == [(f"reply:{write.pk}:1", "done"), (f"reply:{write.pk}:2", "pending")]
    _work()
    again = FakeSent.objects.get(to=NEW)
    assert again.message_id == f"<{write.reply.message_id}>" != first
    assert _write(a).status == "sent"
    # 지난 판의 반송이 늦게 와도 지금 판은 그대로.
    assert _delivery(first, reason="늦은 반송") == 200
    assert _write(a).status == "sent"


def test_scenario_8_complaint_then_mark_sent(desk: tuple[Seat, Seat]) -> None:
    a, _ = desk
    write = _sent(a)
    assert _delivery(f"<{write.reply.message_id}>", "complaint") == 200
    write = _write(a)
    assert (write.status, write.reply.reason) == ("complained", "수신 거부")
    with with_tenant(a.tenant):
        assert BlockedAddress.objects.get().kind == "complaint"
    assert _act(a, write, "reply_mark") == 303
    assert _write(a).status == "sent"
    assert "주소 고쳐 다시 보내기" not in _page(a)


def test_soft_bounce_does_not_block_address(desk: tuple[Seat, Seat]) -> None:
    a, _ = desk
    write = _sent(a)
    assert _delivery(f"<{write.reply.message_id}>", permanent=False, reason="사서함 가득") == 200
    assert _write(a).status == "bounced"
    with with_tenant(a.tenant):
        assert not BlockedAddress.objects.exists()
    assert _act(a, write, "reply_resend", to=CUSTOMER) == 303
    assert _write(a).reply.edition == 2


def test_bounce_before_send_confirmation_stays_bounced(
    desk: tuple[Seat, Seat], monkeypatch: pytest.MonkeyPatch
) -> None:
    """서비스가 접수 응답보다 반송 웹훅을 먼저 보냈다 — 보냄 확인이 반송을 덮지 않는다."""
    a, _ = desk
    _confirm(a, _case(a))
    send = fake.FakeMailService.send

    def bounce_first(self: fake.FakeMailService, mail: Any) -> str:
        assert _delivery(mail.message_id, reason="바로 반송") == 200
        return send(self, mail)

    monkeypatch.setattr(fake.FakeMailService, "send", bounce_first)
    _work()
    write = _write(a)
    assert (write.status, write.reply.reason) == ("bounced", "바로 반송")
    assert _rows(write) == [(f"reply:{write.pk}:1", "done")]


# ── 시나리오 9: 8번째 실패·Rejected·알 수 없음 ─────────────────────────────────────────────


def test_scenario_9_eighth_failure_is_failed_and_resend_same_address(
    desk: tuple[Seat, Seat],
) -> None:
    a, _ = desk
    _confirm(a, _case(a))
    FakeFault.objects.create(kind="unavailable", remaining=outbox.MAX_ATTEMPTS)
    for _ in range(outbox.MAX_ATTEMPTS - 1):
        _work()
        assert _write(a).status == "waiting"
        _due()  # 재시도 시각 당기기
    _work()
    write = _write(a)
    assert write.status == "failed" and not write.reply.rejected
    assert _rows(write) == [(f"reply:{write.pk}:1", "dead")]
    page = _page(a)
    assert "실패" in page and "답장 다시 보내기" in page and "주소 고쳐" not in page
    assert (
        "직접 보냄" not in page and _act(a, write, "reply_mark") == 409
    )  # 일시 실패는 그대로(#194)

    assert _act(a, write, "reply_resend", to=NEW) == 303  # 같은 주소로만 — 고친 주소는 무시
    write = _write(a)
    assert (write.reply.edition, write.reply.to) == (2, CUSTOMER)
    _work()
    assert _write(a).status == "sent" and FakeSent.objects.get().to == CUSTOMER


@pytest.mark.parametrize("first", ["reply_resend", "reply_mark"])
def test_fix_on_a_row_already_handled_says_why_as_notice(
    desk: tuple[Seat, Seat], first: str
) -> None:
    """칸을 열어 둔 사이 누가 먼저 고쳐 보냈거나 직접 보냄으로 닫았으면 그 줄에 칸이 없다 —
    거절 까닭은 알림으로(#206)."""
    a, _ = desk
    write = _sent(a)
    assert _delivery(f"<{write.reply.message_id}>") == 200
    assert _act(a, write, first, to=NEW) == 303

    url = a.url(f"m/{write.message_id}/")
    r = a.client.post(url, {"action": "reply_resend", "to": "late@example.com"})
    assert r.status_code == 409
    body = r.content.decode()
    done = "(다시 보낸|직접 보냄으로 처리한)"
    alert = rf'role="alert"[^>]*autofocus.*?<span>[^<]*이미 {done} 답장입니다\.'
    assert re.search(alert, body, re.DOTALL)
    assert 'name="to"' not in body


def test_scenario_9_rejected_resends_only_to_a_fixed_address(desk: tuple[Seat, Seat]) -> None:
    """받지 않아 실패한 답장은 반송처럼 [주소 고쳐 다시 보내기][직접 보냄] — 같은 주소로는 다시
    보내지 않는다(#194, 명세 #84 결정 2026-12-11)."""
    a, _ = desk
    _confirm(a, _case(a))
    FakeFault.objects.create(kind="rejected")
    _work()
    write = _write(a)
    assert (write.status, write.reply.rejected) == ("failed", True)
    assert write.reply.reason == "가짜: 받는 이 주소를 받지 않음"
    page = _page(a)
    assert "받는 이 주소를 받지 않음" in page
    assert f"{CUSTOMER} 답장 주소 고쳐 다시 보내기" in page
    assert f"{CUSTOMER} 답장 직접 보냄으로 표시" in page
    assert f'aria-label="{CUSTOMER} 답장 다시 보내기"' not in page  # 같은 주소 다시 보내기 없음
    assert _act(a, write, "reply_resend") == 409
    r = a.client.post(a.url(f"m/{write.message_id}/"), {"action": "reply_resend", "to": CUSTOMER})
    assert r.status_code == 409  # 고치지 않은 주소 — 칸 오류로 까닭
    body = r.content.decode()
    assert 'aria-invalid="true"' in body and "메일 서비스가 받지 않은 주소입니다" in body
    assert _write(a).status == "failed"
    # 운영 재큐도 막는다 — 다시 보내기는 늘 새 판.
    row = Outbox.objects.get(topic=replies.TOPIC)
    with pytest.raises(Rejected):
        outbox.requeue(row.pk, actor="test")
    row.refresh_from_db()
    assert row.status == "dead"

    assert _act(a, write, "reply_resend", to=NEW) == 303  # 고친 주소로는 새 판
    write = _write(a)
    assert (write.status, write.reply.edition, write.reply.to) == ("waiting", 2, NEW)


def test_rejected_can_be_marked_sent(desk: tuple[Seat, Seat]) -> None:
    """받지 않아 실패한 답장은 [직접 보냄]으로 닫을 수 있다(#194)."""
    a, _ = desk
    _confirm(a, _case(a))
    FakeFault.objects.create(kind="rejected")
    _work()
    write = _write(a)
    assert _act(a, write, "reply_mark") == 303
    assert _write(a).status == "sent"


def _unknown(who: Seat) -> Write:
    _confirm(who, _case(who))
    FakeFault.objects.create(kind="crash")
    _work()
    write = _write(who)
    assert write.status == "unknown"
    return write


@pytest.mark.parametrize(("found", "state"), [("sent", "sent"), ("failed", "failed")])
def test_scenario_9_unknown_is_looked_up_every_10_minutes(
    desk: tuple[Seat, Seat], found: str, state: str
) -> None:
    a, _ = desk
    write = _unknown(a)
    assert _rows(write) == [(f"reply:{write.pk}:1", "unknown")]
    page = _page(a)
    assert "알 수 없음" in page and "답장 다시 보내기" not in page and "직접 보냄" not in page

    job = registry.get("connector.look_unknown")
    assert job is not None and (job.scope, job.cron_text) == ("global", "*/10 * * * *")
    assert _look(T0 + timedelta(minutes=9)) == {"looked": 0}
    assert _look(T0 + timedelta(minutes=10)) == {"looked": 1}  # 서비스도 아직 모른다
    write = _write(a)
    assert (write.status, write.reply.looked_at) == ("unknown", T0 + timedelta(minutes=10))

    FakeSent.objects.update(state=found)
    assert _look(T0 + timedelta(minutes=20)) == {"looked": 1}
    assert _write(a).status == state
    assert _rows(write) == [(f"reply:{write.pk}:1", "unknown")]  # Outbox 행은 그대로


@pytest.fixture
def staff(desk: tuple[Seat, Seat]) -> Seat:
    return seat(desk[0].tenant.slug, role="staff")


@pytest.mark.parametrize("action", ["reply_resend", "reply_mark"])
def test_unknown_after_24h_admin_only_with_confirmation(
    desk: tuple[Seat, Seat], staff: Seat, action: str
) -> None:
    a, _ = desk
    write = _unknown(a)
    early, late = T0 + timedelta(hours=23), T0 + timedelta(hours=24)
    assert _act(a, write, action, early, sure="1") == 409  # 24시간 전에는 아무도
    assert "직접 보냄 표시" not in _page(a, early)

    page = _page(staff, late)
    assert "직접 보냄 표시" not in page and "답장 다시 보내기" not in page
    assert _act(staff, write, action, late, sure="1") == 409  # 직원은 24시간 뒤에도 못 쓴다
    assert _write(a).status == "unknown"

    page = _page(a, late)
    assert "직접 보냄 표시" in page and "답장 다시 보내기" in page
    if action == "reply_resend":
        assert _act(a, write, action, late) == 409  # 「두 번 갈 수 있습니다」 확인 없이
        assert "두 번 갈 수 있습니다" in _page(a, late, f"?ask={write.message_id}")
    assert _act(a, write, action, late, sure="1") == 303
    write = _write(a)
    if action == "reply_resend":
        assert (write.status, write.reply.edition) == ("waiting", 2)
        assert [s for _, s in _rows(write)] == ["unknown", "pending"]
    else:
        assert (write.status, write.reply.edition) == ("sent", 1)


# ── 잠금 겹침 ───────────────────────────────────────────────────────────────────────────────


def _lock_waiters() -> int:
    with connection.cursor() as c:
        c.execute("SELECT count(*) FROM pg_locks WHERE NOT granted")
        row = c.fetchone()
        return int(row[0]) if row else 0


def _wait_for_lock_waiter(deadline: float = 3.0) -> bool:
    """다른 연결이 행 잠금을 기다리기 시작하는 사건을 기다린다."""
    end = time.monotonic() + deadline
    while time.monotonic() < end:
        if _lock_waiters():
            return True
    return False


@pytest.fixture
def committed(transactional_db: None, desk: tuple[Seat, Seat]) -> Iterator[tuple[Seat, Seat]]:
    yield desk


def test_bounce_waits_for_handler_lock(committed: tuple[Seat, Seat]) -> None:
    """처리기가 답장을 잠그고 보냄 확인을 쓰는 동안 온 반송은 잠금을 기다렸다가 그 위에 쓴다 —
    잠금이 없으면 반송이 먼저 쓰고 처리기의 「보냄」이 덮는다."""
    a, _ = committed
    _confirm(a, _case(a))
    write = _write(a)
    with with_tenant(a.tenant):
        assert replies._move(write.pk, 1, OutboxMoved("sending"))
    mid = f"<{write.reply.message_id}>"
    results: list[int] = []

    def bounce() -> None:
        try:
            results.append(_delivery(mid, reason="겹친 반송"))
        finally:
            connection.close()

    other = threading.Thread(target=bounce)
    with with_tenant(a.tenant), transaction.atomic():
        locked = replies._lock(write.pk)  # 처리기와 같은 잠금
        assert locked is not None
        other.start()
        waited = _wait_for_lock_waiter()
        replies._apply(locked, OutboxMoved("done"))
    other.join(timeout=5)
    assert waited and results == [200]
    write = _write(a)
    assert (write.status, write.reply.reason) == ("bounced", "겹친 반송")


# ── 하루 상한 ──────────────────────────────────────────────────────────────────────────────


def test_daily_limit_defers_to_next_day(
    desk: tuple[Seat, Seat], monkeypatch: pytest.MonkeyPatch
) -> None:
    a, b = desk
    monkeypatch.setattr(replies, "DAILY_LIMIT", 1)
    _confirm(a, _case(a))
    assert _post(_mail(a, subject="두 번째 문의")) == 200
    [second] = [m for m in _cases(a) if m.state == "pending"]  # 같은 시각 두 건 — 순서 없음
    _confirm(a, second)
    _confirm(b, _case(b))  # 다른 테넌트는 제 몫
    rows = Outbox.objects.filter(topic=replies.TOPIC)
    tomorrow = datetime(2026, 12, 11, tzinfo=T0.tzinfo) - timedelta(hours=9)  # 서울 0시
    assert sorted(r.due_at for r in rows.filter(tenant=a.tenant)) == [T0, tomorrow]
    assert [r.due_at for r in rows.filter(tenant=b.tenant)] == [T0]
    assert "하루 1통 상한" in _page(a)
    _work()
    assert FakeSent.objects.count() == 2
    _work(tomorrow)
    assert FakeSent.objects.count() == 3


@pytest.mark.parametrize(
    ("fault", "state", "reason"),
    [
        ("unavailable", "failed", "가짜: 메일 서비스에 닿지 못함"),
        ("crash", "unknown", "가짜: 보낸 뒤 답을 못 받음"),
        ("rejected", "failed", "가짜: 받는 이 주소를 받지 않음"),  # 받지 않은 이유는 그대로
    ],
)
def test_deferred_then_failed_shows_failure_reason_not_deferral(
    desk: tuple[Seat, Seat], monkeypatch: pytest.MonkeyPatch, fault: str, state: str, reason: str
) -> None:
    """하루 상한으로 미뤘던 답장이 실패·알 수 없음으로 끝나면 까닭은 실패 이유다 — 미룬 까닭
    「…에 보냅니다」는 보내기 시작할 때 끝난다(#199)."""
    a, _ = desk
    monkeypatch.setattr(replies, "DAILY_LIMIT", 1)
    _sent(a)
    assert _post(_mail(a, subject="두 번째 문의")) == 200
    [second] = [m for m in _cases(a) if m.state == "pending"]
    _confirm(a, second)
    with with_tenant(a.tenant):
        assert "하루 1통 상한" in Write.objects.get(message=second).reply.reason
    with transaction.atomic():
        Outbox.objects.filter(topic=replies.TOPIC, status="pending").update(
            max_attempts=1, due_at=T0
        )
    FakeFault.objects.create(kind=fault)
    _work()
    with with_tenant(a.tenant):
        write = Write.objects.select_related("reply").get(message=second)
    assert (write.status, write.reply.reason) == (state, reason)
    assert "보냅니다" not in _page(a)


# ── 검토 명령 ──────────────────────────────────────────────────────────────────────────────


def _cmd(*args: str) -> str:
    out = StringIO()
    with use_clock(FixedClock(T0)):
        call_command(*args, stdout=out)
    return out.getvalue()


def test_review_commands_drive_failure_states(desk: tuple[Seat, Seat]) -> None:
    a, _ = desk
    _confirm(a, _case(a))
    assert _cmd("fake_mail", "fail", "unavailable") == "fail unavailable ×1\n"
    _work()
    assert _cmd("fake_mail", "due", "--last-try") == "due pending=1 lease_expired=0\n"
    _cmd("fake_mail", "fail", "unavailable")
    _work()
    assert _write(a).status == "failed"  # 마지막 시도로 당겨 곧바로 dead

    _act(a, _write(a), "reply_resend")
    _cmd("fake_mail", "fail", "crash")
    _work()
    assert _write(a).status == "unknown"
    assert _cmd("fake_reply", "age") == "age unknown=1\n"
    _cmd("fake_mail", "lookup", "sent", "--to", CUSTOMER)
    out = StringIO()
    with use_clock(FixedClock(T0 + timedelta(minutes=1))):  # T0 회차는 워커가 이미 돌았다
        call_command("kit_jobs", "run", "connector.look_unknown", stdout=out)
    assert out.getvalue() == "connector.look_unknown ok {'looked': 1}\n"
    assert _write(a).status == "sent"

    assert _cmd("fake_mail", "delivery", "bounce").startswith("200 ")
    assert _write(a).status == "bounced"
    with with_tenant(a.tenant):
        assert BlockedAddress.objects.filter(address=CUSTOMER).exists()
