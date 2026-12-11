"""공용 확인: 웹과 Slack 이 같은 확인을 쓴다.

한 트랜잭션 안에서 확인(원장 확인 줄, `via` 기록) · 엑셀 쓰기 일감 · 카드 갱신 자리를 함께 만든다.
흐름이 쓰기를 미루면(`write_held`) 일감 없이 확인 줄만 남는다.
어느 하나가 실패하면 아무것도 남지 않는다.

- `confirm`: 사람이 고친 폼 값으로(웹). 빈 칸이면 흐름이 `flows.Missing` 을 낸다.
- `confirm_draft`: 저장된 초안 그대로(Slack). 빈 칸이 있으면 확인하지 않고 그 칸 수를 돌려준다.
- 카드 갱신 자리(`on_card_change`·`card_changed`)는 `intake.card_hooks` 에 있다. 같은 트랜잭션에서
  불린다.
"""

from __future__ import annotations

from typing import Literal

from django.contrib.auth.models import AbstractBaseUser
from django.db import transaction
from django.http import QueryDict

from connector import writes
from intake import flows, services
from intake.card_hooks import CARD_HOOKS, card_changed, on_card_change
from intake.models import Message

AlreadyDecided = services.AlreadyDecided
Via = Literal["web", "slack"]
__all__ = [
    "CARD_HOOKS",
    "AlreadyDecided",
    "card_changed",
    "confirm",
    "confirm_draft",
    "on_card_change",
]


@transaction.atomic
def confirm(message_id: str, post: QueryDict, by: AbstractBaseUser, *, via: Via) -> flows.Confirmed:
    _flow(message_id).lock_confirm(message_id)
    result = services.confirm(message_id, post, by, via=via)
    message = Message.objects.select_related("paste").get(pk=message_id)
    if not flows.of(message).write_held(message):
        writes.enqueue(message_id)
    card_changed(message)
    return result


def _flow(message_id: str) -> flows.Flow:
    return flows.of(Message.objects.select_related("paste").get(pk=message_id))


@transaction.atomic
def confirm_draft(message_id: str, by: AbstractBaseUser, *, via: Via) -> int:
    """저장된 초안 그대로 확인. 확인했으면 0, 아니면 빈 칸 수(애매 칸·AI 후보만 있는 칸 포함)."""
    _flow(message_id).lock_confirm(message_id)
    message = Message.objects.select_for_update().select_related("paste").get(pk=message_id)
    if message.state not in Message.OPEN:
        raise AlreadyDecided(message.state)
    flow = flows.of(message)
    if missing := flow.missing(message):
        return len(missing)
    confirm(message_id, flow.confirm_form(message), by, via=via)
    return 0
