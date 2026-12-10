"""웹훅 다음 단계 갈고리의 기본값 — 받는 주소 → 테넌트 → 거름 → 저장은 뒤 티켓이 꽂는다.

설정 `AX_MAIL_HOOKS = {"inbound": 점 경로, "delivery": 점 경로}`.
"""

from __future__ import annotations

import logging

from mailgate.service import DeliveryEvent, InboundMail

log = logging.getLogger(__name__)


def drop_inbound(mail: InboundMail) -> None:
    log.info("인바운드 갈고리 없음 — 버림")


def drop_delivery(events: list[DeliveryEvent]) -> None:
    log.info("반송 갈고리 없음 — %d건 버림", len(events))
