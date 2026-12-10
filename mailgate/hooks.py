"""반송 갈고리의 기본값 — 반송 처리는 뒤 티켓이 꽂는다. 인바운드는 `intake.mail_in.receive`.

설정 `AX_MAIL_HOOKS = {"inbound": 점 경로, "delivery": 점 경로}`.
"""

from __future__ import annotations

import logging

from mailgate.service import DeliveryEvent

log = logging.getLogger(__name__)


def drop_delivery(events: list[DeliveryEvent]) -> None:
    log.info("반송 갈고리 없음 — %d건 버림", len(events))
