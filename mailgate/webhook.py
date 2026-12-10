"""인바운드·반송 웹훅 문지기 — 명세 「웹훅 순서」의 앞 세 단계.

① 서명(틀리면 401) ② 시각 창 5분(밖이면 401) ③ 이벤트 id 재전송 막기(24시간, 두 번째는 200 이고
갈고리를 부르지 않는다) → 해석한 메일·이벤트를 갈고리(`AX_MAIL_HOOKS`)에 넘긴다.

이벤트 id 줄과 갈고리는 한 트랜잭션이다. 갈고리가 실패하면 줄도 남지 않아 서비스가 다시 보낸
같은 이벤트를 받는다. 유일 제약이 다중 프로세스에서도 한 번만을 지킨다.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import timedelta
from typing import Any, Literal

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils.module_loading import import_string
from sandcorp_kit.core.clock import now

from mailgate.models import WebhookEvent
from mailgate.service import BadSignature, MailService

WINDOW = timedelta(minutes=5)
KEEP = timedelta(hours=24)
ACTION = "mailgate.webhook"

type Outcome = Literal["accepted", "replayed"]


class Expired(BadSignature):
    """서명은 맞는데 시각 창 밖이다."""


def _hook(kind: str) -> Callable[[Any], None]:
    return import_string(settings.AX_MAIL_HOOKS[kind])  # type: ignore[no-any-return]


def _security(reason: str, **meta: str) -> None:
    from sandcorp_kit.audit.security import record_security

    record_security(ACTION, reason, meta=meta)


def receive(svc: MailService, headers: Mapping[str, str], body: bytes) -> Outcome:
    try:
        signed = svc.verify(headers, body)
    except BadSignature:
        _security("signature_invalid")
        raise
    if abs(now() - signed.at) > WINDOW:
        _security("signature_expired", event_id=signed.event_id[:100])
        raise Expired("시각 창 밖")
    if signed.kind == "inbound":
        payload: object = svc.parse_inbound(body)
    else:
        payload = svc.parse_delivery(body)
    with transaction.atomic():
        WebhookEvent.objects.filter(received_at__lt=now() - KEEP).delete()
        try:
            with transaction.atomic():
                WebhookEvent.objects.create(event_id=signed.event_id, received_at=now())
        except IntegrityError:
            return "replayed"
        _hook(signed.kind)(payload)
    return "accepted"
