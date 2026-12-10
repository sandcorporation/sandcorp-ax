"""문의 메일 답장: 쓰기(`Write` target=mail_reply)·`ReplyMail`·Outbox `intake.reply` 처리기.

확인(`intake.confirming.confirm`)과 같은 트랜잭션에서 `enqueue` 가 답장 줄과 Outbox 행을 쓴다 —
웹 요청은 메일 서비스를 부르지 않는다. 워커가 처리기(`ReplyHandler`)로 업무 정의의 보내는 길
(`OutletKind`)에 보낸다. 보낸 이 이름은 고객사(테넌트 이름), `Reply-To` 는 그 업무의 문의 주소,
`In-Reply-To`·`References` 는 받은 메일을 잇고, `X-AX-Reply` 머리가 우리 답장임을 알린다.

답장 상태는 `mailgate.reply.reply_next` 로만 옮긴다. 쓰기 줄의 상태 값은 `Write.Status` 다
(대기 = `queued`, 나머지는 `ReplyState` 와 같은 값).
"""

from __future__ import annotations

import logging
from typing import Any

from django.conf import settings
from django.db import transaction
from sandcorp_kit.core import outbox
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import current_tenant
from sandcorp_kit.core.errors import Rejected, Transient
from sandcorp_kit.core.ids import new_ulid
from sandcorp_kit.core.models import Outbox

from connector.models import ReplyMail, Write
from intake import flows
from intake.config_flow import ConfigFlow
from intake.models import FlowSettings, MailHead, Message
from mailgate import service as mail
from mailgate.reply import BadMove, Event, OutboxMoved, OutboxStatus, ReplyState, reply_next

log = logging.getLogger(__name__)

TOPIC = "intake.reply"
HEADER = "X-AX-Reply"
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


def _move(write: Write, event: Event, **fields: Any) -> bool:
    """`reply_next` 로 옮겨 저장한다. 못 가는 간선이면 그대로 두고 거짓."""
    try:
        to = reply_next(state_of(write), event)
    except BadMove:
        log.warning("답장 %s: %s 에서 %r — 그대로", write.pk, write.status, event)
        return False
    write.status, write.updated_at = _TO_STATUS[to], now()
    write.save(update_fields=["status", "updated_at"])
    reply = write.reply
    for k, v in fields.items():
        setattr(reply, k, v)
    if fields:
        reply.save(update_fields=list(fields))
    return True


def _mid(value: str) -> str:
    return value.strip().strip("<>").strip()


def _new_message_id() -> str:
    domain = settings.AX_MAIL_FROM.rpartition("@")[2] or "example.invalid"
    return f"{new_ulid().lower()}@{domain}"


def _subject(head: MailHead | None) -> str:
    subject = head.subject if head else ""
    return subject if subject.lower().startswith("re:") else f"Re: {subject}".strip()


def _key(write: Write, edition: int) -> str:
    return f"reply:{write.pk}:{edition}"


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
    )
    outbox.enqueue(
        TOPIC,
        {"write": write.pk, "edition": reply.edition},
        idempotency_key=_key(write, reply.edition),
    )
    return write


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


def _outgoing(write: Write, reply: ReplyMail) -> mail.OutgoingMail:
    message = write.message
    # 보내는 길은 관리자가 고른 `FlowSettings.reply_route`(#102). 안 고른 옛 건은 우리 발송 주소.
    mine = FlowSettings.current(message.paste.flow)
    outlet: mail.OutletKind = "customer" if mine.reply_route == "customer" else "ours"
    head = MailHead.objects.filter(paste_id=message.paste_id).first()
    headers = {HEADER: str(write.pk)}
    if head is not None and head.message_id:
        theirs = f"<{_mid(head.message_id)}>"
        headers["In-Reply-To"] = theirs
        headers["References"] = " ".join(filter(None, (head.references.strip(), theirs)))
    return mail.OutgoingMail(
        from_name=current_tenant().name,
        from_addr=settings.AX_MAIL_FROM,
        to=reply.to,
        subject=reply.subject,
        text=reply.text,
        reply_to=mine.inquiry_address,
        headers=headers,
        message_id=f"<{reply.message_id}>",
        via=outlet,
    )


class ReplyHandler:
    """Outbox `intake.reply` 처리기. 행은 판 하나 — 지난 판의 행이면 손대지 않는다."""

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
        if not _move(write, OutboxMoved("sending")):
            return  # 반송·직접 보냄 표시 등으로 이미 끝났다
        reply = write.reply
        try:
            mail.service().send(_outgoing(write, reply))
        except (mail.SendRejected, mail.NotConnected) as e:
            write.reply.reason = str(e)[:500] or type(e).__name__
            write.reply.save(update_fields=["reason"])
            raise Rejected(write.reply.reason) from e
        except mail.SendUnavailable as e:
            if row.attempts < row.max_attempts:  # 다시 대기로(워커 `retry`)
                _move(write, OutboxMoved("pending"))
            raise Transient(str(e) or "메일 서비스에 닿지 못함") from e
        _move(write, OutboxMoved("done"), sent_at=now())

    def lookup(self, row: Outbox) -> outbox.Seen:
        """임대가 끝난 행 — 서비스에 우리 `Message-ID` 를 묻는다. 실패면 다시 보낸다."""
        write = self._write(row)
        if write is None:
            return outbox.Seen.DONE
        found = mail.service().lookup(f"<{write.reply.message_id}>")
        if found == "sent":
            _move(write, OutboxMoved("done"), sent_at=now())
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
            reason = write.reply.reason or error[:500]
            _move(write, OutboxMoved(status), reason=reason)
