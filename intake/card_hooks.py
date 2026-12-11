"""카드 갱신 자리: 건이 바뀌거나 새 확인 필요 건이 준비됐을 때 Slack 쪽이 걸어 둔 함수를 부른다.

부르는 쪽(확인·보류·버림·되살림·엑셀 쓰기·AI 후보 채움)은 Slack 을 모른다. 걸린 함수는 부르는
쪽 트랜잭션 안에서 DB 줄(Outbox)만 쌓는다 — 그 트랜잭션이 롤백되면 카드 일도 없다.

- `on_card_change`: 건의 상태가 바뀌었다(카드를 지금 상태로 다시 그릴 자리).
- `on_case_ready`: 새 확인 필요 건이 AI 후보 채움까지 끝났다(카드를 넣을 자리).
- `on_case_purged`: 보관 기한(90일)이 지나 건의 본문·주소를 비웠다(카드를 지운 꼴로 고칠 자리).
  지우기 트랜잭션이 끝난 뒤 부른다 — 카드 일이 실패해도 지우기는 남는다.
- `on_ai_limit`: 그달 AI 사용이 80%·100% 에 닿았다(관리자 채널 알림 자리). 한 달에 몇 번
  불려도 된다 — 걸린 쪽이 달마다 한 번만 보낸다.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Literal

from intake.models import Message

CardHook = Callable[[Message], None]
type Percent = Literal[80, 100]
LimitHook = Callable[[Percent, str], None]

CARD_HOOKS: list[CardHook] = []
READY_HOOKS: list[CardHook] = []
PURGE_HOOKS: list[CardHook] = []
LIMIT_HOOKS: list[LimitHook] = []


def on_card_change(hook: CardHook) -> CardHook:
    CARD_HOOKS.append(hook)
    return hook


def on_case_ready(hook: CardHook) -> CardHook:
    READY_HOOKS.append(hook)
    return hook


def on_case_purged(hook: CardHook) -> CardHook:
    PURGE_HOOKS.append(hook)
    return hook


def on_ai_limit(hook: LimitHook) -> LimitHook:
    LIMIT_HOOKS.append(hook)
    return hook


def card_changed(message: Message) -> None:
    """건의 상태가 바뀌었다 — 그 건의 카드를 다시 그릴 자리(걸린 함수가 없으면 아무 일 없음)."""
    for hook in CARD_HOOKS:
        hook(message)


def cases_ready(messages: Iterable[Message]) -> None:
    """확인할 건들이 카드에 그릴 준비가 됐다(AI 후보 채움 끝·AI 없음)."""
    for message in messages:
        for hook in READY_HOOKS:
            hook(message)


def case_purged(message: Message) -> None:
    """건의 본문·주소를 보관 기한이 지나 비웠다."""
    for hook in PURGE_HOOKS:
        hook(message)


def ai_limit(percent: Percent, month: str) -> None:
    """그달(`YYYY-MM`) AI 사용이 `percent` 에 닿았다."""
    for hook in LIMIT_HOOKS:
        hook(percent, month)
