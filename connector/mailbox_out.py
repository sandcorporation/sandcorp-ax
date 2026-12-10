"""연결 메일함으로 답장 보내기(명세 #101 「보내기」, `reply_route=customer`).

답장 한 판을 MIME 으로 지어 키트 `send_mime` 으로 보낸다. 같은 연결로 받은 건(Outlook)은 받은
메시지의 공급자 id 를 `reply_to` 로 넘겨 Graph `reply` 로 같은 스레드에 답하고, 전달로 받은 건은
새 메일(Graph `sendMail`·Gmail `messages.send`)에 `In-Reply-To`·`References` 를 단다.

키트 오류는 `mailgate.service` 의 보내기 오류로 옮긴다 — 처리기(`connector.replies.ReplyHandler`)가
우리 발송 길과 같은 갈래로 다룬다. 연결 상태 둘만 따로: 다시 연결해야 하면 `Reconnect`(일시 실패),
끊었으면 `Disconnected`(받지 않음).

보낸 뒤 끊긴(알 수 없음) 답장은 `look` 이 그 연결의 보낸편지함(키트 `find_sent`)에서 찾는다 — 읽기
범위가 있는 연결만. 없으면(Gmail·보내기만 허락한 Outlook) 부르지 않고 24시간 뒤 사람이 판정한다.
"""

from __future__ import annotations

import logging
from datetime import datetime
from email.message import EmailMessage
from email.utils import formataddr

from sandcorp_kit.core.errors import (
    KitError,
    NeedsHuman,
    NotFound,
    NotPermitted,
    Rejected,
    Transient,
)
from sandcorp_kit.mailbox import service
from sandcorp_kit.mailbox.models import MailConnection

from mailgate import service as mail

log = logging.getLogger(__name__)

_DISCONNECTED = "mailbox_disconnected"
_RECONNECT = "mailbox_reconnect_needed"
READ_SCOPE = "mail.read"


class Reconnect(Exception):
    """보내는 연결이 `needs_reconnect` — 보내지 않았다. 다시 연결되면 다음 시도에 보낸다."""


class Disconnected(Exception):
    """보내는 연결을 끊었다(또는 없다) — 보내지 않았다. 같은 연결로는 다시 보내지 않는다."""


def mime(out: mail.OutgoingMail) -> bytes:
    """답장 한 통의 MIME(본문 text/plain UTF-8)."""
    msg = EmailMessage()
    msg["From"] = formataddr((out.from_name, out.from_addr))
    msg["To"] = out.to
    msg["Subject"] = out.subject
    if out.reply_to and out.reply_to.lower() != out.from_addr.lower():
        msg["Reply-To"] = out.reply_to
    if out.message_id:
        msg["Message-ID"] = out.message_id
    for name, value in out.headers.items():
        msg[name] = value
    msg.set_content(out.text, charset="utf-8")
    return msg.as_bytes()


def send(connection_id: str, out: mail.OutgoingMail, *, reply_to: str | None = None) -> None:
    """문맥 테넌트의 그 연결로 보낸다. `reply_to` 는 같은 연결로 받은 메시지의 공급자 id(Graph).

    `Reconnect`·`Disconnected`, 그 밖은 `SendRejected`(이 요청만 거부 — 예: 보낸 이가 계정과 달라
    `ErrorSendAsDenied`)·`SendUnavailable`(429·5xx·닿지 못함)·`SendUncertain`(보낸 뒤 끊김)."""
    line = MailConnection.objects.filter(pk=connection_id).first() if connection_id else None
    if line is None:
        raise Disconnected("보내는 연결이 없습니다.")
    try:
        service.send_mime(line, mime(out), reply_to=reply_to)
    except NotPermitted as e:
        if e.code == _DISCONNECTED:
            raise Disconnected(str(e)) from None
        if e.code == _RECONNECT:
            raise Reconnect(str(e)) from None
        raise mail.SendRejected(str(e)) from None
    except NotFound as e:
        raise Disconnected(str(e)) from None
    except NeedsHuman as e:
        raise mail.SendUncertain(str(e)) from None
    except Transient as e:
        raise mail.SendUnavailable(str(e)) from None
    except Rejected as e:
        raise mail.SendRejected(str(e)) from None


def reads(line: MailConnection) -> bool:
    """받기 범위(`Mail.Read`)를 허락받은 Outlook 연결인가 — 받은·보낸편지함을 읽을 수 있다."""
    return line.provider == "microsoft" and READ_SCOPE in {s.lower() for s in line.scopes}


def look(
    connection_id: str,
    *,
    to: str,
    in_reply_to: str | None = None,
    conversation_id: str | None = None,
    window: tuple[datetime, datetime],
) -> mail.Lookup:
    """보낸편지함에서 받는 이 + `In-Reply-To`(또는 `conversationId`) + 보낸 시각 창으로 찾는다.
    하나면 `sent`, 없거나 둘 이상이면 판정하지 않고 `unknown`. 읽을 수 없는 연결이면 부르지
    않는다(`unknown`)."""
    line = MailConnection.objects.filter(pk=connection_id).first() if connection_id else None
    if line is None or not reads(line):
        return "unknown"
    try:
        found = service.find_sent(
            line, to=to, in_reply_to=in_reply_to, conversation_id=conversation_id, window=window
        )
    except KitError:  # 다시 연결 필요·끊음·닿지 못함 — 다음 회차에 다시
        log.warning("연결 %s: 보낸편지함 조회 실패", connection_id, exc_info=True)
        return "unknown"
    return "sent" if len(found) == 1 else "unknown"
