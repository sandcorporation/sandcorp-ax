"""메일 보내기: 실패해도 요청을 실패로 돌리지 않는다 — 로그와 감사 원장(`mail.failed`)에 남긴다."""

from __future__ import annotations

import logging
from collections.abc import Sequence

from django.core.mail import send_mail
from sandcorp_kit.audit.record import record_change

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
