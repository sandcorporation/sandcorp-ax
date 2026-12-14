"""메일 보내기: 실패해도 요청을 실패로 돌리지 않는다 — 로그와 감사 원장(`mail.failed`)에 남긴다.

업무 변경과 함께 남겨야 하는 메일은 `queue` 로 같은 트랜잭션에 쌓고 worker 가 보낸다(`Queued`).
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from django.core.mail import send_mail
from sandcorp_kit.audit.record import record_change
from sandcorp_kit.core import outbox
from sandcorp_kit.core.errors import Rejected
from sandcorp_kit.core.models import Outbox

log = logging.getLogger(__name__)


def send(
    subject: str,
    body: str,
    to: Sequence[str],
    *,
    target_type: str,
    target_id: object,
    tenant_id: str | None = None,
) -> bool:
    """보냈으면 True. 메일 서버가 응답하지 않는 등 실패하면 기록하고 False."""
    try:
        send_mail(subject, body, None, list(to))
    except Exception as e:  # 백엔드마다 오류 꼴이 다르다 — 어떤 실패도 일을 되돌리지 않는다
        log.exception("메일 발송 실패: %s %s", target_type, target_id)
        record_change(
            "mail.failed",
            target_type=target_type,
            target_id=target_id,
            changes={},
            meta={"subject": subject, "error": type(e).__name__},
            tenant_id=tenant_id,
        )
        return False
    return True


def queue(
    topic: str,
    subject: str,
    body: str,
    to: Sequence[str],
    *,
    target_type: str,
    target_id: object,
    key: str,
) -> None:
    """메일 한 통의 Outbox 일감 — 부른 쪽이 롤백되면 없다. `topic` 은 `Queued` 로 등록한다."""
    payload = {
        "subject": subject,
        "body": body,
        "to": list(to),
        "target_type": target_type,
        "target_id": target_id,
    }
    outbox.enqueue(topic, payload, idempotency_key=key)


@dataclass(frozen=True)
class Queued:
    """`queue` 한 메일의 Outbox 처리기.

    보내는 중에 끊긴 메일은 나갔을 수 있어 다시 보내지 않는다(키트 `unknown`). 보내기에 실패하면
    다시 시도하지 않고(`dead`) `undelivered` 로 업무 쪽 표시를 되돌린다.
    """

    undelivered: Callable[[Outbox], None]

    def send(self, row: Outbox) -> None:
        if not send(**row.payload, tenant_id=row.tenant_id):
            raise Rejected("메일 발송 실패")

    def lookup(self, row: Outbox) -> outbox.Seen:
        return outbox.Seen.UNKNOWN

    def failed(self, row: Outbox, error: str) -> None:
        if row.status == Outbox.Status.DEAD:
            self.undelivered(row)
