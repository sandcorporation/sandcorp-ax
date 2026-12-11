"""답장 상태 전이 — `reply_next(상태, 사건) -> 상태` (명세 #84 「답장 상태」).

DB 없는 순수 함수다. 화면·웹훅·Outbox 처리기·주기 lookup 은 답장 상태를 이것으로만 옮긴다.
못 가는 간선은 `BadMove`. 누가·언제(관리자만, 24시간 뒤) 다시 보내기·직접 보냄 표시를 할 수
있는지는 부르는 쪽이 따진다 — 여기는 상태만 본다.

사건:
- `OutboxMoved(status)` — kit Outbox 행 상태 변화(`pending`·`sending`·`done`·`dead`·`unknown`).
- `Delivered(kind)` — 반송·수신 거부 웹훅(`MailService.parse_delivery` 의 `DeliveryEvent.kind`).
- `Looked(result)` — 주기 작업의 `MailService.lookup` 결과(`sent`·`failed`·`unknown`).
- `RESEND` — 다시 보내기(늘 새 Outbox 행이라 대기로 돌아간다).
- `MARK_SENT` — 직접 보냄 표시.
- `CUT` — 보내는 연결 메일함을 끊었다(대기 답장은 곧바로 실패, 이유 「연결 끊음」).

다시 보내기의 예외 간선(`may_resend`): 서비스가 받지 않아 실패한 판(`rejected`)은 같은 주소로 다시
보내지 않는다 — **주소를 고친** 새 판만 허용한다(반송처럼, 명세 #84 결정 2026-12-11). 이유가
「연결 끊음」이면 주소 대신 **보내는 곳을 바꾼** 새 판으로 허용한다(같은 연결은 거부). 직접 보냄
표시도 받지 않아 실패한 판에서 할 수 있다(어느 판에서 되는지는 부르는 쪽이 따진다).

반송·수신 거부가 보냄 확인(`done`·lookup `sent`)보다 먼저 와도 된다: 보내는 중 → 반송, 그 뒤의
보냄 확인은 그대로(오류 아님). 반송·수신 거부 뒤의 `unknown`(보냈는지 모름)도 반송이 더 확실하니
그대로 둔다.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Literal

from mailgate.service import Lookup

type OutboxStatus = Literal["pending", "sending", "done", "dead", "unknown"]
type DeliveryKind = Literal["bounce", "complaint"]


class ReplyState(StrEnum):
    QUEUED = "queued"
    SENDING = "sending"
    SENT = "sent"
    FAILED = "failed"
    UNKNOWN = "unknown"
    BOUNCED = "bounced"
    COMPLAINED = "complained"

    @property
    def label(self) -> str:
        return _LABELS[self]


_LABELS = {
    ReplyState.QUEUED: "대기",
    ReplyState.SENDING: "보내는 중",
    ReplyState.SENT: "보냄",
    ReplyState.FAILED: "실패",
    ReplyState.UNKNOWN: "알 수 없음",
    ReplyState.BOUNCED: "반송",
    ReplyState.COMPLAINED: "수신 거부",
}


@dataclass(frozen=True, slots=True)
class OutboxMoved:
    status: OutboxStatus


@dataclass(frozen=True, slots=True)
class Delivered:
    kind: DeliveryKind


@dataclass(frozen=True, slots=True)
class Looked:
    result: Lookup


@dataclass(frozen=True, slots=True)
class Resend:
    pass


@dataclass(frozen=True, slots=True)
class MarkSent:
    pass


@dataclass(frozen=True, slots=True)
class Cut:
    pass


RESEND = Resend()
MARK_SENT = MarkSent()
CUT = Cut()

type Event = OutboxMoved | Delivered | Looked | Resend | MarkSent | Cut

LOST = "연결 끊김"
"""보내는 연결이 `needs_reconnect` — 일시 실패로 다시 시도하고, 8번째에 실패(dead)의 이유."""
CUT_REASON = "연결 끊음"
"""보내는 연결을 끊었다(`disconnected`) — 서비스가 받지 않은 실패(`rejected`)의 이유."""


class BadMove(ValueError):
    """이 상태에서 이 사건은 일어날 수 없다."""

    def __init__(self, state: ReplyState, event: Event) -> None:
        super().__init__(f"답장 상태 {state.value} 에서 {event!r} 로 갈 수 없다")
        self.state = state
        self.event = event


_S = ReplyState
_BOUNCED_OR_COMPLAINED = frozenset({_S.BOUNCED, _S.COMPLAINED})

# (사건 → {출발 상태: 도착 상태}). 출발 상태가 없으면 못 가는 간선.
_EDGES: dict[Event, dict[ReplyState, ReplyState]] = {
    # kit Outbox: lease(pending·sending → sending), retry, finish, give_up, uncertain.
    OutboxMoved("sending"): {_S.QUEUED: _S.SENDING, _S.SENDING: _S.SENDING},
    OutboxMoved("pending"): {_S.SENDING: _S.QUEUED},
    OutboxMoved("done"): {
        _S.SENDING: _S.SENT,
        **{s: s for s in _BOUNCED_OR_COMPLAINED},
    },
    OutboxMoved("dead"): {_S.SENDING: _S.FAILED},
    OutboxMoved("unknown"): {
        _S.SENDING: _S.UNKNOWN,
        **{s: s for s in _BOUNCED_OR_COMPLAINED},
    },
    Delivered("bounce"): {
        _S.SENDING: _S.BOUNCED,
        _S.SENT: _S.BOUNCED,
        _S.UNKNOWN: _S.BOUNCED,
        _S.BOUNCED: _S.BOUNCED,
    },
    Delivered("complaint"): {
        _S.SENDING: _S.COMPLAINED,
        _S.SENT: _S.COMPLAINED,
        _S.UNKNOWN: _S.COMPLAINED,
        _S.COMPLAINED: _S.COMPLAINED,
    },
    Looked("sent"): {
        _S.UNKNOWN: _S.SENT,
        _S.SENT: _S.SENT,
        **{s: s for s in _BOUNCED_OR_COMPLAINED},
    },
    Looked("failed"): {_S.UNKNOWN: _S.FAILED},
    Looked("unknown"): {_S.UNKNOWN: _S.UNKNOWN},
    RESEND: {s: _S.QUEUED for s in (_S.FAILED, _S.UNKNOWN, *_BOUNCED_OR_COMPLAINED)},
    MARK_SENT: {s: _S.SENT for s in (_S.FAILED, _S.UNKNOWN, *_BOUNCED_OR_COMPLAINED)},
    CUT: {_S.QUEUED: _S.FAILED},
}

EVENTS: tuple[Event, ...] = tuple(_EDGES)
"""모든 사건 — 전이표 시험이 상태 × 사건 전체를 돈다."""


def reply_next(state: ReplyState, event: Event) -> ReplyState:
    """`state` 에서 `event` 가 일어난 뒤의 답장 상태. 못 가는 간선이면 `BadMove`."""
    edges = _EDGES.get(event)
    if edges is None or state not in edges:
        raise BadMove(state, event)
    return edges[state]


def may_resend(
    state: ReplyState, *, rejected: bool, reason: str, same_outlet: bool, fixed: bool = False
) -> bool:
    """다시 보내기를 받아들이나 — `RESEND` 간선이 있고, 서비스가 받지 않은 실패면 「연결 끊음」은
    보내는 곳(길·연결)을 바꿨을 때만, 그 밖은 받는 이 주소를 고쳤을(`fixed`) 때만."""
    if state not in _EDGES[RESEND]:
        return False
    if state is _S.FAILED and rejected:
        return not same_outlet if reason == CUT_REASON else fixed
    return True
