"""문의 메일 답장: 쓰기(`Write` target=mail_reply)·`ReplyMail`·Outbox `intake.reply` 처리기.

확인(`intake.confirming.confirm`)과 같은 트랜잭션에서 `enqueue` 가 답장 줄과 Outbox 행을 쓴다 —
웹 요청은 메일 서비스를 부르지 않는다. 워커가 처리기(`ReplyHandler`)로 판에 적힌 보내는 길
(`ReplyMail.route` — 판을 만들 때의 `FlowSettings.reply_route`)에 보낸다. 보낸 이 이름은
고객사(테넌트 이름), `Reply-To` 는 그 업무의 문의 주소, `In-Reply-To`·`References` 는 받은 메일을
잇고, `X-AX-Reply` 머리가 우리 답장임을 알린다.

`customer` 면 그 연결 메일함으로(`connector.mailbox_out`, 명세 #101): 다시 연결이 필요하면 보내지
않고 일시 실패(8번째 「연결 끊김」), 끊었으면 받지 않음(「연결 끊음」 — 보내는 곳을 바꾼 다시
보내기만).

답장 상태는 `mailgate.reply.reply_next` 로만 옮긴다. 쓰기 줄의 상태 값은 `Write.Status` 다
(대기 = `queued`, 나머지는 `ReplyState` 와 같은 값).
"""

from __future__ import annotations

import logging
import re
from datetime import date, datetime, time, timedelta
from typing import Any, Literal

from django.conf import settings
from django.contrib.auth.models import AbstractBaseUser
from django.db import transaction
from django.db.models import QuerySet
from django.db.models.functions import Lower
from django.utils import timezone
from sandcorp_kit.core import outbox
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import current_tenant, with_tenant
from sandcorp_kit.core.errors import NeedsHuman, Rejected, Transient
from sandcorp_kit.core.ids import new_ulid
from sandcorp_kit.core.models import Outbox
from sandcorp_kit.mailbox.models import MailConnection
from sandcorp_kit.mailbox.provider import DsnReport

from accounts import korean
from connector import mailbox_out
from connector.models import ReplyMail, Write
from intake import flows
from intake.config_flow import ConfigFlow, is_address
from intake.models import FlowSettings, LedgerEntry, MailHead, Message
from mailgate import service as mail
from mailgate.models import BlockedAddress
from mailgate.reply import (
    CUT,
    CUT_REASON,
    LOST,
    MARK_SENT,
    RESEND,
    BadMove,
    Delivered,
    Event,
    Looked,
    OutboxMoved,
    OutboxStatus,
    ReplyState,
    may_resend,
    reply_next,
)
from mailgate.service import Lookup

log = logging.getLogger(__name__)

TOPIC = "intake.reply"
HEADER = "X-AX-Reply"
DAILY_LIMIT = 500
"""테넌트 하루 답장 상한. 넘으면 다음 빈 날 0시에 보낸다(대기 + 까닭)."""
HORIZON_DAYS = 30
LOOK_EVERY = timedelta(minutes=10)
LOOK_BATCH = 50
DECIDE_AFTER = timedelta(hours=24)
DSN_WINDOW = timedelta(hours=1)
W = Write.Status

_TO_STATUS = {ReplyState.QUEUED: W.WAITING} | {
    s: W(s.value) for s in ReplyState if s is not ReplyState.QUEUED
}
_TO_STATE = {v: k for k, v in _TO_STATUS.items()}
STILL = (W.SENDING, W.UNKNOWN, W.BOUNCED, W.COMPLAINED)
"""대기·실패 말고도 사람이 볼 답장 상태(쓰기 상태 화면이 날짜와 상관없이 보인다)."""


class NoAddress(flows.Missing):
    """답장 받는 이 칸이 없는 업무 정의 — 확인하지 않는다."""


def state_of(write: Write) -> ReplyState:
    return _TO_STATE[W(write.status)]


def _lock(pk: int) -> Write | None:
    """답장 쓰기 줄을 잠가 읽는다(트랜잭션 안에서). 처리기·반송 웹훅·주기 lookup·화면이 같은
    답장을 함께 고치지 않게 — 답장 상태와 `ReplyMail` 칸은 이 잠금 아래서만 쓴다."""
    return (
        Write.objects.select_for_update(of=("self",))
        .select_related("reply")
        .filter(pk=pk, target=Write.Target.MAIL_REPLY)
        .first()
    )


def _apply(write: Write, event: Event, **fields: Any) -> bool:
    """잠근 줄을 `reply_next` 로 옮겨 저장한다. 못 가는 간선이면 그대로 두고 거짓."""
    before = state_of(write)
    try:
        to = reply_next(before, event)
    except BadMove:
        log.warning("답장 %s: %s 에서 %r — 그대로", write.pk, write.status, event)
        return False
    write.status, write.updated_at = _TO_STATUS[to], now()
    write.save(update_fields=["status", "updated_at"])
    if to is ReplyState.UNKNOWN and before is not ReplyState.UNKNOWN:
        fields |= {"unknown_since": now(), "looked_at": now()}
    if to is ReplyState.SENDING and before is not to:
        fields = {"reason": ""} | fields  # 미룬 까닭은 보내기 시작하면 끝 — 실패 이유 칸을 비운다
    if to is ReplyState.SENT and before is not to:
        fields = {"reason": ""} | fields  # 미룬 까닭·반송 이유는 보냄에서 지운다
        if not write.reply.sent_at:
            fields["sent_at"] = now()
    _note(write, **fields)
    return True


def _note(write: Write, **fields: Any) -> None:
    reply = write.reply
    for k, v in fields.items():
        setattr(reply, k, v)
    if fields:
        reply.save(update_fields=list(fields))


def _move(pk: int, edition: int, event: Event, **fields: Any) -> bool:
    """잠그고 옮긴다. 그사이 다시 보내기로 판이 바뀌었으면 손대지 않고 거짓."""
    with transaction.atomic():
        write = _lock(pk)
        if write is None or write.reply.edition != edition:
            return False
        return _apply(write, event, **fields)


def _mid(value: str) -> str:
    return value.strip().strip("<>").strip()


def _new_message_id() -> str:
    domain = settings.AX_MAIL_FROM.rpartition("@")[2] or "example.invalid"
    return f"{new_ulid().lower()}@{domain}"


_FORWARD_HEAD = re.compile(r"^\s*(?:(?:fwd?|전달)\s*:\s*)+", re.IGNORECASE)


def _subject(head: MailHead | None) -> str:
    """답장 제목 — 전달받은 메일의 「Fwd:」·「전달:」 머리는 떼고 「Re:」 하나만 붙인다."""
    subject = _FORWARD_HEAD.sub("", head.subject if head else "")
    return subject if subject.lower().startswith("re:") else f"Re: {subject}".strip()


def _key(write: Write, edition: int) -> str:
    return _key_of(write.pk, edition)


def _key_of(write_pk: int, edition: int) -> str:
    return f"reply:{write_pk}:{edition}"


def _day_start(day: date) -> datetime:
    return timezone.make_aware(datetime.combine(day, time.min))


def _due() -> tuple[datetime, str]:
    """보낼 때와 미룬 까닭. 문맥 테넌트의 그날 답장 행이 `DAILY_LIMIT` 이면 다음 빈 날 0시로."""
    today = timezone.localdate(now())
    rows = Outbox.objects.filter(tenant=current_tenant(), topic=TOPIC)
    for ahead in range(HORIZON_DAYS):
        day = today + timedelta(days=ahead)
        start = _day_start(day)
        if rows.filter(
            due_at__gte=start, due_at__lt=_day_start(day + timedelta(days=1))
        ).count() < (DAILY_LIMIT):
            if ahead == 0:
                return now(), ""
            return start, f"하루 {DAILY_LIMIT}통 상한 — {day:%m월 %d일}에 보냅니다."
    raise Refused(f"하루 {DAILY_LIMIT}통 상한이 {HORIZON_DAYS}일 뒤까지 찼습니다.")


def outlet(flow_key: str) -> dict[str, str]:
    """판을 만들 때의 보내는 곳 — 관리자가 고른 `reply_route`(#102)와 그 연결·계정 주소.
    안 고른 옛 업무는 서비스 발송 주소."""
    mine = FlowSettings.current(flow_key)
    if mine.reply_route != "customer":
        return {"route": "ours", "connection_id": "", "account": ""}
    line = MailConnection.objects.filter(pk=mine.mailbox_id).first() if mine.mailbox_id else None
    return {
        "route": "customer",
        "connection_id": mine.mailbox_id,
        "account": line.address if line else "",
    }


def _queue(write: Write, reply: ReplyMail) -> None:
    due, why = _due()
    if why:
        _note(write, reason=why)
    outbox.enqueue(
        TOPIC,
        {"write": write.pk, "edition": reply.edition},
        idempotency_key=_key(write, reply.edition),
        due_at=due,
    )


def enqueue(message: Message, flow: ConfigFlow) -> Write:
    """확인 직후(같은 트랜잭션): 답장 쓰기 줄 + `ReplyMail` + Outbox 행. 이미 있으면 그 줄."""
    found = Write.objects.filter(message=message).first()
    if found is not None:
        return found
    to, text = flow.reply(message)
    if not to:
        field = flow.reply_to_field
        raise NoAddress([{"field": field.name if field else "", "msg": "고객 메일"}])
    head = MailHead.objects.filter(paste_id=message.paste_id).first()
    write = Write.objects.create(message=message, target=Write.Target.MAIL_REPLY)
    reply = ReplyMail.objects.create(
        write=write,
        to=to,
        subject=_subject(head)[:998],
        text=text,
        message_id=_new_message_id(),
        **outlet(message.paste.flow),
    )
    _queue(write, reply)
    return write


def blocked(address: str) -> BlockedAddress | None:
    """문맥 테넌트의 막힌 주소 줄(반송 hard·수신 거부). 없으면 None."""
    return BlockedAddress.objects.filter(address=address.strip().lower()).first()


def our_message_ids(*candidates: str) -> frozenset[str]:
    """`candidates` 가운데 문맥 테넌트가 보낸 답장의 `Message-ID` — 받은 메일이 이것이면 루프."""
    ids = {_mid(c) for c in candidates} - {""}
    if not ids:
        return frozenset()
    found = ReplyMail.objects.filter(message_id__in=ids).values_list("message_id", flat=True)
    return frozenset(found)


def answered_pastes(ids: set[str]) -> list[str]:
    """`Message-ID` 들 가운데 우리 답장이 답한 건의 묶음 id."""
    found = ReplyMail.objects.filter(message_id__in={_mid(i) for i in ids})
    return list(found.values_list("write__message__paste_id", flat=True))


def _outgoing(write: Write, reply: ReplyMail, head: MailHead | None) -> mail.OutgoingMail:
    """이 판의 메일. 보내는 길·계정은 판에 적힌 것(`ReplyMail.route`·`account`)."""
    mine = FlowSettings.current(write.message.paste.flow)
    outlet: mail.OutletKind = "customer" if reply.route == "customer" else "ours"
    headers = {HEADER: str(write.pk)}
    if head is not None and head.message_id:
        theirs = f"<{_mid(head.message_id)}>"
        headers["In-Reply-To"] = theirs
        headers["References"] = " ".join(filter(None, (head.references.strip(), theirs)))
    return mail.OutgoingMail(
        from_name=current_tenant().name,
        from_addr=reply.account if outlet == "customer" else settings.AX_MAIL_FROM,
        to=reply.to,
        subject=reply.subject,
        text=reply.text,
        reply_to=mine.inquiry_address,
        headers=headers,
        message_id=f"<{reply.message_id}>",
        via=outlet,
    )


class Refused(Exception):
    """다시 보내기·직접 보냄 표시를 할 수 없다 — 글은 화면 알림 그대로."""


def decided(write: Write) -> bool:
    """알 수 없음에 든 지 24시간이 지났다 — 사람이 판정할 때."""
    since = write.reply.unknown_since or write.updated_at
    return now() - since >= DECIDE_AFTER


def _ledger(write: Write, action: str, by: AbstractBaseUser, **data: Any) -> None:
    message = write.message
    LedgerEntry.objects.create(
        action=action, actor_id=by.pk, paste_id=message.paste_id, message=message, data=data
    )


def _open(message_id: str) -> Write:
    write = (
        Write.objects.select_for_update(of=("self",))
        .select_related("reply", "message")
        .filter(message_id=message_id, target=Write.Target.MAIL_REPLY)
        .first()
    )
    if write is None:
        raise Refused("답장이 없습니다.")
    return write


def _unknown_gate(write: Write, *, admin: bool, sure: bool) -> None:
    if not decided(write):
        raise Refused("알 수 없음은 24시간 동안 메일 서비스에 다시 묻습니다.")
    if not admin:
        raise Refused("알 수 없는 답장은 관리자만 처리합니다.")
    if not sure:
        raise Refused("「두 번 갈 수 있습니다」 확인을 거치지 않았습니다.")


def _settled(write: Write, doing: str) -> str:
    """처리할 수 없다는 글 — 누가 먼저 처리했으면 누가·무엇으로 했는지 함께 말한다(#131-49)."""
    state = state_of(write)
    entry = (
        LedgerEntry.objects.filter(
            message_id=write.message_id,
            action__in=(LedgerEntry.Action.REPLY_MARKED, LedgerEntry.Action.REPLY_RESENT),
        )
        .select_related("actor")
        .order_by("-at", "-pk")
        .first()
    )
    who = ""
    if entry is not None and entry.actor is not None:
        actor = entry.actor
        who = (actor.get_full_name() or actor.email.split("@")[0]).strip()
    if entry is not None and state in (ReplyState.SENT, ReplyState.SENDING, ReplyState.QUEUED):
        by = f"{who}{korean.i(who)} " if who else "먼저 "
        if entry.action == LedgerEntry.Action.REPLY_MARKED:
            return f"{by}이미 직접 보냄으로 처리한 답장입니다."
        return f"{by}이미 다시 보낸 답장입니다. 상태 화면을 새로 고쳐 보세요."
    if state is ReplyState.SENT:
        return "이미 나간 답장입니다."
    return f"지금은 {doing} 수 없습니다."


def _connected(connection_id: str) -> bool:
    """보내는 곳으로 고른 연결이 있고 지금 연결됨인가 — 끊기·다시 연결 필요면 다시 보내지 않는다."""
    return (
        bool(connection_id)
        and MailConnection.objects.filter(pk=connection_id, status="connected").exists()
    )


@transaction.atomic
def resend(
    message_id: str, by: AbstractBaseUser, *, to: str = "", admin: bool = False, sure: bool = False
) -> Write:
    """다시 보내기 — 늘 새 판(+1)·새 `Message-ID`·새 Outbox 행.

    실패(일시)·알 수 없음은 같은 주소로, 반송·수신 거부와 서비스가 받지 않아 실패한 판(`rejected`,
    「연결 끊음」 빼고)은 고친 주소(`to`)로만(#194). 막힌 주소는 거절. 알 수 없음은 24시간 뒤
    관리자가 `sure` 로만.
    """
    write = _open(message_id)
    reply, state = write.reply, state_of(write)
    now_out = outlet(write.message.paste.flow)
    same = (now_out["route"], now_out["connection_id"]) == (reply.route, reply.connection_id)
    fixing = needs_fixed_address(state, rejected=reply.rejected, reason=reply.reason)
    address = to.strip() if fixing else reply.to
    if fixing and not is_address(address):
        raise Refused("고친 받는 이 주소를 넣으세요.")
    fixed = fixing and address.lower() != reply.to.lower()
    if not may_resend(
        state, rejected=reply.rejected, reason=reply.reason, same_outlet=same, fixed=fixed
    ):
        if state is ReplyState.FAILED and reply.reason == CUT_REASON:
            raise Refused("끊은 연결로는 다시 보내지 않습니다. 보내는 곳을 바꾼 뒤 다시 보내세요.")
        if state is ReplyState.FAILED and reply.rejected:
            raise Refused(
                f"메일 서비스가 받지 않은 주소입니다. 주소를 고쳐 보내세요: {reply.reason}"
            )
        raise Refused(_settled(write, "다시 보낼"))
    if now_out["route"] == "customer" and not _connected(now_out["connection_id"]):
        raise Refused("보내는 곳 메일함 연결이 필요합니다. 메일함을 연결해 고른 뒤 다시 보내세요.")
    if state is ReplyState.UNKNOWN:
        _unknown_gate(write, admin=admin, sure=sure)
    elif state not in (ReplyState.FAILED, ReplyState.BOUNCED, ReplyState.COMPLAINED):
        raise Refused(_settled(write, "다시 보낼"))
    if blocked(address) is not None:
        raise Refused(f"{address}{korean.eun(address)} 반송·수신 거부로 막힌 주소입니다.")
    if not _apply(write, RESEND):
        raise Refused(_settled(write, "다시 보낼"))
    _note(
        write,
        edition=reply.edition + 1,
        to=address,
        message_id=_new_message_id(),
        reason="",
        rejected=False,
        sent_at=None,
        unknown_since=None,
        looked_at=None,
        **now_out,
    )
    _queue(write, reply)
    _ledger(write, LedgerEntry.Action.REPLY_RESENT, by, edition=reply.edition, to=address)
    return write


def needs_fixed_address(state: ReplyState, *, rejected: bool, reason: str) -> bool:
    """이 판은 주소를 고쳐서만 다시 보내나 — 반송·수신 거부, 서비스가 받지 않은 실패(「연결 끊음」
    빼고). 화면의 [주소 고쳐 다시 보내기][직접 보냄]도 이것을 따른다(#194)."""
    if state in (ReplyState.BOUNCED, ReplyState.COMPLAINED):
        return True
    return state is ReplyState.FAILED and rejected and reason != CUT_REASON


@transaction.atomic
def mark_sent(message_id: str, by: AbstractBaseUser, *, admin: bool = False) -> Write:
    """「직접 보냄 표시」 — 반송·수신 거부·서비스가 받지 않은 실패(#194)는 누구나, 알 수 없음은
    24시간 뒤 관리자만."""
    write = _open(message_id)
    state = state_of(write)
    reply = write.reply
    if state is ReplyState.UNKNOWN:
        _unknown_gate(write, admin=admin, sure=True)
    elif state is ReplyState.FAILED:
        if not needs_fixed_address(state, rejected=reply.rejected, reason=reply.reason):
            raise Refused(_settled(write, "직접 보냄으로 표시할"))
    elif state not in (ReplyState.BOUNCED, ReplyState.COMPLAINED):
        raise Refused(_settled(write, "직접 보냄으로 표시할"))
    _apply(write, MARK_SENT)
    _ledger(write, LedgerEntry.Action.REPLY_MARKED, by, edition=write.reply.edition)
    return write


def waiting(connection_id: str) -> QuerySet[ReplyMail]:
    """그 연결로 나갈 대기 답장(문맥 테넌트) — 끊으면 실패가 되고, 다시 연결되면 나간다.
    끊기·다시 연결·메일 연결 화면의 수가 모두 이것을 센다."""
    return ReplyMail.objects.filter(
        connection_id=connection_id, route="customer", write__status=W.WAITING
    )


def cut(connection_id: str) -> int:
    """연결을 끊었다(문맥 테넌트) — 그 연결로 보낼 대기 답장을 곧바로 실패(「연결 끊음」,
    받지 않음)로. 남은 Outbox 행은 처리기가 지금 판이 대기가 아니라 손대지 않는다. 옮긴 수."""
    moved = 0
    pks = waiting(connection_id).values_list("write_id", flat=True)
    for pk in list(pks):
        with transaction.atomic():
            write = _lock(pk)
            if write is not None and write.reply.connection_id == connection_id:
                moved += _apply(write, CUT, reason=CUT_REASON, rejected=True)
    return moved


def hasten(connection_id: str) -> int:
    """연결을 다시 했다(문맥 테넌트) — 「연결 끊김」으로 미뤄 둔 그 연결의 대기 답장을 다음
    재시도까지 기다리지 않고 지금 보내게 kit `outbox.hasten` 으로 당긴다(임대 중 행은 그대로).
    당긴 행 수."""
    pending = waiting(connection_id).filter(reason=LOST).values_list("write_id", "edition")
    keys = [_key_of(pk, edition) for pk, edition in pending]
    if not keys:
        return 0
    ids = Outbox.objects.filter(
        tenant=current_tenant(), topic=TOPIC, idempotency_key__in=keys
    ).values_list("pk", flat=True)
    return outbox.hasten(topic=TOPIC, ids=list(ids))


def on_delivery(events: list[mail.DeliveryEvent]) -> None:
    """반송·수신 거부 웹훅 갈고리(`AX_MAIL_HOOKS["delivery"]`). 테넌트는 우리 `Message-ID` 로.

    지금 판의 `Message-ID` 일 때만 옮긴다(지난 판의 반송은 버림). hard 반송·수신 거부 주소는 그
    테넌트의 막힌 주소에 넣는다.
    """
    for event in events:
        mid = _mid(event.message_id)
        reply = (
            ReplyMail.unscoped(reason="반송 웹훅: Message-ID 로 테넌트 찾기")
            .filter(message_id=mid)
            .select_related("tenant")
            .first()
        )
        if reply is None:
            log.info("반송: 모르는 Message-ID — 버림")
            continue
        with with_tenant(reply.tenant):
            _delivered(reply, event.kind, event.reason, permanent=event.permanent)


def _delivered(
    reply: ReplyMail, kind: Literal["bounce", "complaint"], why: str, *, permanent: bool
) -> bool:
    """문맥 테넌트의 그 답장(지금 판)을 반송·수신 거부로 옮긴다. hard 반송·수신 거부는 막힌 주소."""
    with transaction.atomic():
        write = _lock(reply.write_id)
        if write is None or write.reply.message_id != reply.message_id:
            return False
        label = "수신 거부" if kind == "complaint" else "반송"
        reason = (why or label)[:500]
        moved = _apply(write, Delivered(kind), reason=reason)
        if moved and (permanent or kind == "complaint"):
            BlockedAddress.objects.get_or_create(
                address=write.reply.to.strip().lower(),
                defaults={"kind": kind, "reason": reason},
            )
        return moved


def _bounced(report: DsnReport) -> ReplyMail | None:
    """반송 보고가 가리키는 문맥 테넌트의 답장. 우리 `Message-ID` 면 그것, 아니면(공급자가
    `Message-ID` 를 바꿨을 때) 받는 이 + `In-Reply-To`(답한 받은 메일) + 보낸 시각 ±1시간으로
    하나만 맞을 때. 못 찾거나 둘 이상이면 None — 상태를 바꾸지 않는다."""
    mid = _mid(report.original_message_id)
    if mid and (found := ReplyMail.objects.filter(message_id=mid).first()) is not None:
        return found
    answered = _mid(report.original_in_reply_to)
    to = {a.strip().lower() for a in (*report.original_to, *report.failed)} - {""}
    if not answered or not to or report.received_at is None:
        return None
    around = (report.received_at - DSN_WINDOW, report.received_at + DSN_WINDOW)
    rows = list(
        ReplyMail.objects.annotate(to_lower=Lower("to")).filter(
            to_lower__in=to,
            sent_at__range=around,
            write__message__paste__mail__message_id=answered,
        )[:2]
    )
    return rows[0] if len(rows) == 1 else None


def on_dsn(reports: list[DsnReport]) -> int:
    """연결 메일함 받은편지함의 반송 보고(문맥 테넌트) — 찾은 답장을 반송(hard)으로. 옮긴 수."""
    moved = 0
    for report in reports:
        reply = _bounced(report)
        if reply is None:
            log.info("반송 보고: 맞는 답장 없음 — 그대로")
            continue
        moved += _delivered(reply, "bounce", "반송", permanent=True)
    return moved


def look_unknown() -> int:
    """알 수 없는 답장 한 묶음을 서비스에 묻는다(`Looked`). Outbox 행은 그대로 둔다.

    주기 작업 `connector.look_unknown`(10분)이 부른다. 처리한 답장 수, 물을 때가 된 답장이 없으면 0.
    """
    rows = list(
        ReplyMail.unscoped(reason="주기 lookup: 알 수 없는 답장")
        .filter(write__status=W.UNKNOWN, looked_at__lte=now() - LOOK_EVERY)
        .select_related("tenant", "write__message")[:LOOK_BATCH]
    )
    for reply in rows:
        with with_tenant(reply.tenant):
            try:
                found = _looked(reply, reply.unknown_since or now())
            except Exception:  # 서비스 오류 — 10분 뒤 다시
                log.warning("답장 %s: lookup 실패", reply.write_id, exc_info=True)
                found = "unknown"
            fields: dict[str, Any] = {"looked_at": now()}
            if found == "failed":
                fields["reason"] = "메일 서비스 조회: 보내지 못함"
            _move(reply.write_id, reply.edition, Looked(found), **fields)
    return len(rows)


def _looked(reply: ReplyMail, at: datetime) -> Lookup:
    """그 판이 보내졌나. 우리 발송 길은 메일 서비스에 우리 `Message-ID` 를, 연결 계정은 그 연결의
    보낸편지함에서 받는 이 + `In-Reply-To`(답한 받은 메일, 없으면 그 대화 `conversationId`) +
    `at` ±1시간으로 찾는다(하나면 보냄). 연결 계정은 「보내지 못함」을 가리지 않는다 — 못 찾아도
    알 수 없음 그대로(다시 보내지 않음)."""
    if reply.route != "customer":
        return mail.service().lookup(f"<{reply.message_id}>")
    head = MailHead.objects.filter(paste_id=reply.write.message.paste_id).first()
    theirs = _mid(head.message_id) if head is not None else ""
    thread = head.thread_id.strip() if head is not None else ""
    if not theirs and not thread:  # 답한 메일·대화를 모르면 받는 이·시각만으로는 가리지 않는다
        return "unknown"
    return mailbox_out.look(
        reply.connection_id,
        to=reply.to.strip().lower(),
        in_reply_to=f"<{theirs}>" if theirs else None,
        conversation_id=None if theirs else thread,
        window=(at - DSN_WINDOW, at + DSN_WINDOW),
    )


@outbox.requeue_check(TOPIC)
def _no_requeue(row: Outbox) -> None:
    """답장 Outbox 행은 재큐하지 않는다 — 다시 보내기는 늘 새 판·새 행이다."""
    raise Rejected("답장은 다시 보내기(새 판)로만 보냅니다.")


class ReplyHandler:
    """Outbox `intake.reply` 처리기. 행은 판 하나 — 지난 판의 행이면 손대지 않는다.

    상태는 잠금(`_move`) 아래서만 옮긴다 — 보내는 동안 온 반송이 보냄 확인에 덮이지 않는다.
    """

    def _write(self, row: Outbox) -> Write | None:
        write = (
            Write.objects.select_related("reply", "message__paste")
            .filter(pk=row.payload["write"], target=Write.Target.MAIL_REPLY)
            .first()
        )
        if write is None or write.reply.edition != row.payload["edition"]:
            return None
        return write

    def send(self, row: Outbox) -> None:
        write = self._write(row)
        if write is None:
            return
        edition = write.reply.edition
        if not _move(write.pk, edition, OutboxMoved("sending")):
            return  # 반송·직접 보냄 표시 등으로 이미 끝났다
        reply = write.reply
        try:
            if blocked(reply.to) is not None:
                raise mail.SendRejected(f"{reply.to}{korean.eun(reply.to)} 막힌 주소입니다.")
            self._send(write, reply)
        except mailbox_out.Disconnected as e:
            _note_locked(write.pk, edition, reason=CUT_REASON, rejected=True)
            raise Rejected(CUT_REASON) from e
        except mailbox_out.Reconnect as e:
            # 보내지 않았다 — 일시 실패로 돌려 키트 간격표(1·5·15·60·180·360·720분)대로 다시.
            # 그 안에 다시 연결되면 다음 시도에 보내고, 8번째면 실패(이유 「연결 끊김」).
            _note_locked(write.pk, edition, reason=LOST)
            if row.attempts < row.max_attempts:
                _move(write.pk, edition, OutboxMoved("pending"))
            raise Transient(LOST) from e
        except (mail.SendRejected, mail.NotConnected) as e:
            reason = str(e)[:500] or type(e).__name__
            _note_locked(write.pk, edition, reason=reason, rejected=True)
            raise Rejected(reason) from e
        except mail.SendUncertain as e:
            raise NeedsHuman(str(e) or "보냈는지 모름") from e
        except mail.SendUnavailable as e:
            if row.attempts < row.max_attempts:  # 다시 대기로(워커 `retry`)
                _move(write.pk, edition, OutboxMoved("pending"))
            raise Transient(str(e) or "메일 서비스에 닿지 못함") from e
        _move(write.pk, edition, OutboxMoved("done"))

    def _send(self, write: Write, reply: ReplyMail) -> None:
        head = MailHead.objects.filter(paste_id=write.message.paste_id).first()
        out = _outgoing(write, reply, head)
        if reply.route != "customer":
            mail.service().send(out)
            return
        # 같은 연결로 받은 건은 받은 메시지에 답한다(Graph `reply`, 같은 스레드).
        thread: str | None = None
        if (
            head is not None
            and head.route == MailHead.Route.MAILBOX
            and head.connection_id == reply.connection_id
            and head.provider_id
        ):
            thread = head.provider_id
        mailbox_out.send(reply.connection_id, out, reply_to=thread)

    def lookup(self, row: Outbox) -> outbox.Seen:
        """임대가 끝난 행 — 서비스에 우리 `Message-ID` 를 묻는다. 실패면 다시 보낸다."""
        write = self._write(row)
        if write is None:
            return outbox.Seen.DONE
        found = _looked(write.reply, now())
        if found == "sent":
            _move(write.pk, write.reply.edition, OutboxMoved("done"))
            return outbox.Seen.DONE
        if found == "failed":
            return outbox.Seen.NOT_FOUND
        return outbox.Seen.UNKNOWN

    def failed(self, row: Outbox, error: str) -> None:
        write = self._write(row)
        if write is None:
            return
        status: OutboxStatus = "dead" if row.status == Outbox.Status.DEAD else "unknown"
        with transaction.atomic():
            locked = _lock(write.pk)
            if locked is None or locked.reply.edition != write.reply.edition:
                return
            reason = locked.reply.reason or error[:500]
            _apply(locked, OutboxMoved(status), reason=reason)


def _note_locked(pk: int, edition: int, **fields: Any) -> None:
    with transaction.atomic():
        write = _lock(pk)
        if write is not None and write.reply.edition == edition:
            _note(write, **fields)
