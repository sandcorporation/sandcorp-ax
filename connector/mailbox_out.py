"""연결 메일함으로 답장 보내기(명세 #101 「보내기」, `reply_route=customer`).

답장 한 판을 MIME 으로 지어 키트 `send_mime` 으로 보낸다. 같은 연결로 받은 건(Outlook)은 받은
메시지의 공급자 id 를 `reply_to` 로 넘겨 Graph `reply` 로 같은 스레드에 답하고, 전달로 받은 건은
새 메일(Graph `sendMail`·Gmail `messages.send`)에 `In-Reply-To`·`References` 를 단다.

키트 오류는 `mailgate.service` 의 보내기 오류로 옮긴다 — 처리기(`connector.replies.ReplyHandler`)가
우리 발송 길과 같은 갈래로 다룬다. 연결 상태 둘만 따로: 다시 연결해야 하면 `Reconnect`(일시 실패),
끊었으면 `Disconnected`(받지 않음).
"""

from __future__ import annotations

from email.message import EmailMessage
from email.utils import formataddr

from sandcorp_kit.core.errors import NeedsHuman, NotFound, NotPermitted, Rejected, Transient
from sandcorp_kit.mailbox import service
from sandcorp_kit.mailbox.models import MailConnection

from mailgate import service as mail

_DISCONNECTED = "mailbox_disconnected"
_RECONNECT = "mailbox_reconnect_needed"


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
