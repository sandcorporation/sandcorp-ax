"""공용 확인: 웹과 Slack 이 같은 확인을 쓴다.

한 트랜잭션 안에서 확인(원장 확인 줄, `via` 기록) · 엑셀 쓰기 일감 · 카드 갱신 자리를 함께 만든다.
어느 하나가 실패하면 아무것도 남지 않는다.

- `confirm`: 사람이 고친 폼 값으로(웹). 빈 칸이면 흐름이 `flows.Missing` 을 낸다.
- `confirm_draft`: 저장된 초안 그대로(Slack). 빈 칸이 있으면 확인하지 않고 그 칸 수를 돌려준다.
- `on_card_change`: 카드 갱신 자리에 걸 함수(건을 받는다). 같은 트랜잭션에서 불린다.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Literal

from django.contrib.auth.models import AbstractBaseUser
from django.db import transaction
from django.http import QueryDict

from connector import writes
from intake import flows, services
from intake.models import Message

AlreadyDecided = services.AlreadyDecided
Via = Literal["web", "slack"]
CardHook = Callable[[Message], None]

CARD_HOOKS: list[CardHook] = []


def on_card_change(hook: CardHook) -> CardHook:
    CARD_HOOKS.append(hook)
    return hook


def card_changed(message: Message) -> None:
    """건의 상태가 바뀌었다 — 그 건의 카드를 다시 그릴 자리(걸린 함수가 없으면 아무 일 없음)."""
    for hook in CARD_HOOKS:
        hook(message)


@transaction.atomic
def confirm(message_id: str, post: QueryDict, by: AbstractBaseUser, *, via: Via) -> flows.Confirmed:
    result = services.confirm(message_id, post, by, via=via)
    writes.enqueue(message_id)
    card_changed(Message.objects.get(pk=message_id))
    return result


@transaction.atomic
def confirm_draft(message_id: str, by: AbstractBaseUser, *, via: Via) -> int:
    """저장된 초안 그대로 확인. 확인했으면 0, 아니면 빈 칸 수(애매 칸·AI 후보만 있는 칸 포함)."""
    message = Message.objects.select_for_update().select_related("paste").get(pk=message_id)
    if message.state not in Message.OPEN:
        raise AlreadyDecided(message.state)
    flow = flows.of(message)
    if missing := flow.missing(message):
        return len(missing)
    confirm(message_id, flow.confirm_form(message), by, via=via)
    return 0
