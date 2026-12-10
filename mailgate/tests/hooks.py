"""시험용 갈고리 — 받은 것을 `CALLS` 에 (종류, 값, 그때 테넌트 문맥)으로 남긴다."""

from __future__ import annotations

from typing import Any

from sandcorp_kit.core.context import current_tenant_or_none

from mailgate import inbound
from mailgate.service import DeliveryEvent, InboundMail

CALLS: list[tuple[str, Any, object]] = []
HOOKS = {"inbound": f"{__name__}.record_inbound", "delivery": f"{__name__}.record_delivery"}
BROKEN = {**HOOKS, "inbound": f"{__name__}.broken"}
GATED = {**HOOKS, "inbound": f"{__name__}.gated_inbound"}


def record_inbound(mail: InboundMail) -> None:
    CALLS.append(("inbound", mail, current_tenant_or_none()))


def record_delivery(events: list[DeliveryEvent]) -> None:
    CALLS.append(("delivery", events, current_tenant_or_none()))


def broken(mail: InboundMail) -> None:
    raise RuntimeError("갈고리 실패")


def gated_inbound(mail: InboundMail) -> None:
    """받는 주소 단계(옛 주소 거름) 뒤에만 남긴다 — 진짜 갈고리는 `intake.mail_in.receive`."""
    if not inbound.drop_if_retired(mail):
        record_inbound(mail)
