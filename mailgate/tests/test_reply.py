"""답장 상태 전이표 — 모든 상태 × 사건, 반송이 보냄 확인보다 먼저 오는 순서."""

from __future__ import annotations

from typing import get_args

import pytest
from sandcorp_kit.core.models import Outbox

from mailgate.reply import (
    EVENTS,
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
    MARK_SENT: (None, None, None, None, ST, ST, ST),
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
