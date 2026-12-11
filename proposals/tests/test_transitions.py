"""명세 #215 6절 전이표 — DB 없이 모든 (상태, 사건) 쌍을 돈다."""

from __future__ import annotations

import itertools
from dataclasses import replace

import pytest

from proposals.transitions import (
    EXISTS,
    NOT_SEEN,
    TERMINAL,
    TWO_ROWS,
    Context,
    Event,
    Move,
    Orders,
    Refusal,
    Rejected,
    State,
    next_state,
    suggest_code,
)

S, E, Ord = State, Event, Orders

# 6절 표 그대로: (지금, 사건) → (다음, 묶인 주문)
TABLE: dict[tuple[State, Event], tuple[State, Orders]] = {
    (S.PROPOSED, E.MATCH): (S.MATCHED, Ord.CONFIRMABLE),
    (S.PROPOSED, E.NEW): (S.DRAFT, Ord.WAITING),
    (S.PROPOSED, E.WRITE): (S.WRITING, Ord.WAITING),
    (S.DRAFT, E.MATCH): (S.MATCHED, Ord.CONFIRMABLE),
    (S.DRAFT, E.WRITE): (S.WRITING, Ord.WAITING),
    (S.DRAFT, E.REGISTER_LATER): (S.AWAITING_COPY, Ord.WAITING),
    (S.WRITING, E.JOB_DONE): (S.AWAITING_COPY, Ord.WAITING),
    (S.WRITING, E.JOB_FAILED): (S.STOPPED, Ord.HELD),
    (S.WRITING, E.DISCARD): (S.DISCARDED, Ord.DROPPED),
    (S.STOPPED, E.RESEND): (S.WRITING, Ord.HELD),
    (S.STOPPED, E.MANUAL): (S.AWAITING_COPY, Ord.HELD),
    (S.AWAITING_COPY, E.COPY_ONE): (S.APPLIED, Ord.WRITE),
    (S.AWAITING_COPY, E.COPY_MANY): (S.STOPPED, Ord.HELD),
    (S.AWAITING_COPY, E.FIX_CODE): (S.AWAITING_COPY, Ord.HELD),
    (S.AWAITING_COPY, E.DEADLINE): (S.STOPPED, Ord.HELD),
    (S.PROPOSED, E.DISCARD): (S.DISCARDED, Ord.DROPPED),
    (S.DRAFT, E.DISCARD): (S.DISCARDED, Ord.DROPPED),
    (S.STOPPED, E.DISCARD): (S.DISCARDED, Ord.DROPPED),
    (S.AWAITING_COPY, E.DISCARD): (S.DISCARDED, Ord.DROPPED),
}

PAIRS = list(itertools.product(State, Event))


def _passing(event: Event) -> Context:
    """검사를 모두 지나는 문맥 — 전이표만 본다."""
    code = "C0042"
    return Context(
        can_confirm=True,
        can_write=True,
        code=code,
        # 사본 사건은 기다리는 코드를 본 것이어야 하고, 코드 고치기는 다른 코드여야 한다.
        waiting_code="C0001" if event is E.FIX_CODE else code,
        job_matches=True,
        job_closable=True,
        deadline_passed=True,
    )


@pytest.mark.parametrize(("state", "event"), PAIRS, ids=[f"{s}-{e}" for s, e in PAIRS])
def test_every_pair(state: State, event: Event) -> None:
    got = next_state(state, event, _passing(event))
    if (state, event) in TABLE:
        assert got == Move(*TABLE[state, event])
    else:
        assert isinstance(got, Rejected) and got.reason
        assert got.refusal in (Refusal.ALREADY, Refusal.NOT_ALLOWED)


@pytest.mark.parametrize("state", sorted(TERMINAL))
def test_terminal_states_refuse_everything_as_already(state: State) -> None:
    for event in Event:
        got = next_state(state, event, _passing(event))
        assert got == Rejected(Refusal.ALREADY, f"이미 {state.label}")


def test_terminal_states_are_applied_matched_discarded() -> None:
    assert {S.APPLIED, S.MATCHED, S.DISCARDED} == TERMINAL


@pytest.mark.parametrize(
    ("first_from", "event"),
    sorted(TABLE, key=str),
    ids=[f"{s}-{e}" for s, e in sorted(TABLE, key=str)],
)
def test_same_event_again_says_already(first_from: State, event: Event) -> None:
    after = TABLE[first_from, event][0]
    ctx = _passing(event)
    if event is E.FIX_CODE:  # 두 번째에는 기다리는 코드가 이미 그 코드다
        ctx = replace(ctx, waiting_code=ctx.code)
    got = next_state(after, event, ctx)
    assert isinstance(got, Rejected)
    assert got.refusal is Refusal.ALREADY and got.reason.startswith("이미 ")


def test_second_write_says_already_writing() -> None:
    got = next_state(S.WRITING, E.WRITE, _passing(E.WRITE))
    assert got == Rejected(Refusal.ALREADY, "이미 쓰는 중")


CONFIRM_EVENTS = {E.MATCH, E.NEW}
WRITE_EVENTS = {E.WRITE, E.REGISTER_LATER, E.DISCARD, E.RESEND, E.MANUAL, E.FIX_CODE}


@pytest.mark.parametrize(("state", "event"), sorted(TABLE, key=str))
def test_permission(state: State, event: Event) -> None:
    """같음·새 거래처는 확인 권한, 장부를 바꾸는 사람 사건은 쓰기 권한, 나머지는 시스템 사건."""
    ctx = _passing(event)
    no_confirm = next_state(state, event, replace(ctx, can_confirm=False))
    no_write = next_state(state, event, replace(ctx, can_write=False))
    refused = Rejected(Refusal.FORBIDDEN, "권한 없음")
    assert (no_confirm == refused) is (event in CONFIRM_EVENTS)
    assert (no_write == refused) is (event in WRITE_EVENTS)


@pytest.mark.parametrize(
    ("state", "event"),
    [
        (S.PROPOSED, E.MATCH),
        (S.PROPOSED, E.WRITE),
        (S.DRAFT, E.REGISTER_LATER),
        (S.STOPPED, E.MANUAL),
        (S.AWAITING_COPY, E.FIX_CODE),
    ],
)
def test_code_is_required(state: State, event: Event) -> None:
    got = next_state(state, event, replace(_passing(event), code=""))
    assert isinstance(got, Rejected) and got.refusal is Refusal.CODE_REQUIRED


@pytest.mark.parametrize(
    ("state", "event"),
    [(S.DRAFT, E.WRITE), (S.DRAFT, E.REGISTER_LATER)],
)
@pytest.mark.parametrize("where", ["code_in_copy", "code_in_open"])
def test_duplicate_code_is_refused(state: State, event: Event, where: str) -> None:
    ctx = _passing(event)
    ctx = replace(ctx, code_in_copy=where == "code_in_copy", code_in_open=where == "code_in_open")
    got = next_state(state, event, ctx)
    assert got == Rejected(Refusal.DUPLICATE_CODE, "코드 C0042 는 이미 있습니다")


# 사람이 장부에 넣은 코드를 적는 사건 — 사본에 있는 것이 정상이다.
@pytest.mark.parametrize(("state", "event"), [(S.STOPPED, E.MANUAL), (S.AWAITING_COPY, E.FIX_CODE)])
def test_code_already_in_the_ledger_skips_the_copy_check_but_not_open_proposals(
    state: State, event: Event
) -> None:
    ctx = _passing(event)
    in_copy = next_state(state, event, replace(ctx, code_in_copy=True))
    assert in_copy == Move(S.AWAITING_COPY, Ord.HELD)
    in_open = next_state(state, event, replace(ctx, code_in_open=True))
    assert in_open == Rejected(Refusal.DUPLICATE_CODE, "코드 C0042 는 이미 있습니다")


def test_matching_an_existing_customer_does_not_check_duplicates() -> None:
    ctx = replace(_passing(E.MATCH), code_in_copy=True, code_in_open=True)
    assert next_state(S.PROPOSED, E.MATCH, ctx) == Move(S.MATCHED, Ord.CONFIRMABLE)


@pytest.mark.parametrize("reason", [EXISTS, TWO_ROWS])
def test_resend_is_refused_when_the_code_is_already_in_the_ledger(reason: str) -> None:
    got = next_state(S.STOPPED, E.RESEND, replace(_passing(E.RESEND), stop_reason=reason))
    assert isinstance(got, Rejected) and got.refusal is Refusal.USE_MANUAL
    assert "직접 넣음" in got.reason


@pytest.mark.parametrize("reason", [NOT_SEEN, "엑셀이 읽기 전용"])
def test_resend_is_allowed_for_other_stops(reason: str) -> None:
    got = next_state(S.STOPPED, E.RESEND, replace(_passing(E.RESEND), stop_reason=reason))
    assert got == Move(S.WRITING, Ord.HELD)


def test_discard_while_the_helper_is_writing_is_refused() -> None:
    got = next_state(S.WRITING, E.DISCARD, replace(_passing(E.DISCARD), job_closable=False))
    assert isinstance(got, Rejected) and got.refusal is Refusal.JOB_WRITING


@pytest.mark.parametrize("event", [E.JOB_DONE, E.JOB_FAILED])
def test_result_of_another_job_is_refused(event: Event) -> None:
    got = next_state(S.WRITING, event, replace(_passing(event), job_matches=False))
    assert isinstance(got, Rejected) and got.refusal is Refusal.STALE


@pytest.mark.parametrize("event", [E.COPY_ONE, E.COPY_MANY])
def test_copy_row_of_a_replaced_code_is_refused(event: Event) -> None:
    got = next_state(S.AWAITING_COPY, event, replace(_passing(event), code="C0007"))
    assert isinstance(got, Rejected) and got.refusal is Refusal.STALE


def test_deadline_not_yet_passed_is_refused() -> None:
    got = next_state(
        S.AWAITING_COPY, E.DEADLINE, replace(_passing(E.DEADLINE), deadline_passed=False)
    )
    assert isinstance(got, Rejected) and got.refusal is Refusal.STALE


@pytest.mark.parametrize(
    ("codes", "expected"),
    [
        (["C0001", "C0041", "C0007"], "C0042"),
        (["C0999"], "C1000"),
        (["C9", "C10"], "C11"),
        (["1001", "1002"], "1003"),
        (["거래-2026-004"], "거래-2026-005"),
        (["C0001", "", "  C0002  "], "C0003"),
        ([], ""),
        (["C0001", "D0002"], ""),  # 접두가 섞이면 꼴을 못 읽는다
        (["C0001", "한빛상사"], ""),
    ],
)
def test_suggest_code(codes: list[str], expected: str) -> None:
    assert suggest_code(codes) == expected
