"""답장 상태 전이표 — 모든 상태 × 사건, 반송이 보냄 확인보다 먼저 오는 순서."""

from __future__ import annotations

from typing import get_args

import pytest
from sandcorp_kit.core.models import Outbox

from mailgate.reply import (
    CUT,
    CUT_REASON,
    EVENTS,
    LOST,
    MARK_SENT,
    RESEND,
    BadMove,
    Delivered,
    DeliveryKind,
    Event,
    Looked,
    OutboxMoved,
    OutboxStatus,
    ReplyState,
    may_resend,
    reply_next,
)

Q, SG, ST, F, U, B, C = (
    ReplyState.QUEUED,
    ReplyState.SENDING,
    ReplyState.SENT,
    ReplyState.FAILED,
    ReplyState.UNKNOWN,
    ReplyState.BOUNCED,
    ReplyState.COMPLAINED,
)
STATES = (Q, SG, ST, F, U, B, C)

# 열 순서는 STATES. None 은 못 가는 간선(BadMove).
TABLE: dict[Event, tuple[ReplyState | None, ...]] = {
    #                         대기  보내는중 보냄  실패  모름  반송  수신거부
    OutboxMoved("sending"): (SG, SG, None, None, None, None, None),
    OutboxMoved("pending"): (None, Q, None, None, None, None, None),
    OutboxMoved("done"): (None, ST, None, None, None, B, C),
    OutboxMoved("dead"): (None, F, None, None, None, None, None),
    OutboxMoved("unknown"): (None, U, None, None, None, B, C),
    Delivered("bounce"): (None, B, B, None, B, B, None),
    Delivered("complaint"): (None, C, C, None, C, None, C),
    Looked("sent"): (None, None, ST, None, ST, B, C),
    Looked("failed"): (None, None, None, None, F, None, None),
    Looked("unknown"): (None, None, None, None, U, None, None),
    RESEND: (None, None, None, Q, Q, Q, Q),
    MARK_SENT: (None, None, None, ST, ST, ST, ST),  # 실패는 받지 않은 판만(부르는 쪽, #194)
    CUT: (F, None, None, None, None, None, None),  # 보내는 중이면 처리기가 「연결 끊음」으로 끝낸다
}


def test_every_state_and_event() -> None:
    assert set(TABLE) == set(EVENTS)
    for event, row in TABLE.items():
        for state, want in zip(STATES, row, strict=True):
            if want is None:
                with pytest.raises(BadMove):
                    reply_next(state, event)
            else:
                assert reply_next(state, event) is want, (state, event)


def test_outbox_events_are_kit_statuses() -> None:
    assert set(get_args(OutboxStatus.__value__)) == set(Outbox.Status.values)


@pytest.mark.parametrize("kind", ["bounce", "complaint"])
@pytest.mark.parametrize("confirm", [OutboxMoved("done"), Looked("sent")])
def test_bounce_before_sent_confirmation(kind: DeliveryKind, confirm: Event) -> None:
    state = reply_next(Q, OutboxMoved("sending"))
    state = reply_next(state, Delivered(kind))
    assert reply_next(state, confirm) is state is (B if kind == "bounce" else C)


# 예외 간선: (상태, rejected, 이유, 같은 보내는 곳, 주소 고침) → 다시 보내기를 받아들이나.
DENIED = "공급자가 요청을 거부했다(HTTP 403)"
RESEND_TABLE = [
    (F, False, LOST, True, False, True),  # 「연결 끊김」 8번째 실패 — 다시 연결 뒤 같은 연결로 다시
    (F, False, "", True, False, True),
    (F, True, DENIED, True, False, False),  # 받지 않음 — 같은 주소로는 아니다
    (F, True, DENIED, False, False, False),  # 보내는 곳만 바꿔도 아니다
    (F, True, DENIED, True, True, True),  # 주소를 고쳤으면 허용(#194)
    (F, True, CUT_REASON, True, False, False),  # 끊은 연결 그대로는 거부
    (F, True, CUT_REASON, False, False, True),  # 보내는 곳을 바꿨으면 허용
    (U, False, "", True, False, True),
    (B, False, "반송", True, False, True),
    (Q, False, "", True, False, False),
    (SG, False, "", True, False, False),
    (ST, False, "", True, False, False),
]


@pytest.mark.parametrize(("state", "rejected", "reason", "same", "fixed", "want"), RESEND_TABLE)
def test_resend_exception_edge(
    state: ReplyState, rejected: bool, reason: str, same: bool, fixed: bool, want: bool
) -> None:
    got = may_resend(state, rejected=rejected, reason=reason, same_outlet=same, fixed=fixed)
    assert got is want
    if want:
        assert reply_next(state, RESEND) is Q
