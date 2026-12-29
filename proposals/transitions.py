"""새 거래처 제안의 상태 전이(명세 #215 6절) — DB·Django 를 부르지 않는 순수 함수.

`next_state(지금, 사건, 문맥)` 은 (다음 상태, 묶인 주문이 할 일) 또는 거절을 돌려준다. 표에 없는
쌍과 검사 실패(권한·코드·시점)는 거절이다. 문맥의 값은 부르는 쪽(`proposals.services`)이 제안
행을 잠근 채 채운다.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum

from accounts import korean


class State(StrEnum):
    PROPOSED = "proposed"
    DRAFT = "draft"
    WRITING = "writing"
    AWAITING_COPY = "awaiting_copy"
    STOPPED = "stopped"
    APPLIED = "applied"
    MATCHED = "matched"
    DISCARDED = "discarded"

    @property
    def label(self) -> str:
        return _STATE_LABELS[self]

    @property
    def hint(self) -> str:
        """뜻이 바로 안 읽히는 단계의 짧은 풀이(툴팁). 나머지는 빈 글."""
        return _STATE_HINTS.get(self, "")


_STATE_LABELS = {
    State.PROPOSED: "제안됨",
    State.DRAFT: "초안",
    State.WRITING: "쓰는 중",
    State.AWAITING_COPY: "사본 대기",
    State.STOPPED: "멈춤",
    State.APPLIED: "반영됨",
    State.MATCHED: "맞춤 끝",
    State.DISCARDED: "버림",
}
_STATE_HINTS = {State.AWAITING_COPY: "엑셀에 쓴 줄이 다음 장부 읽기에 보이기를 기다리는 중"}
TERMINAL = frozenset({State.APPLIED, State.MATCHED, State.DISCARDED})
OPEN = tuple(s for s in State if s not in TERMINAL)


class Event(StrEnum):
    MATCH = "match"  # 같음·다른 거래처(같음으로 바꾸기)
    NEW = "new"
    WRITE = "write"
    REGISTER_LATER = "register_later"
    JOB_DONE = "job_done"
    JOB_FAILED = "job_failed"
    DISCARD = "discard"
    RESEND = "resend"
    MANUAL = "manual"
    COPY_ONE = "copy_one"  # 사본에 그 코드 한 줄
    COPY_MANY = "copy_many"  # 사본에 그 코드 두 줄 이상
    FIX_CODE = "fix_code"
    DEADLINE = "deadline"


class Orders(StrEnum):
    """전이 뒤 제안에 묶인 주문이 할 일."""

    CONFIRMABLE = "confirmable"  # 그 코드로 확인 가능
    WAITING = "waiting"  # 거래처 대기
    HELD = "held"  # 보류
    WRITE = "write"  # 주문 쓰기
    DROPPED = "dropped"  # 버림


class Refusal(StrEnum):
    ALREADY = "already"
    NOT_ALLOWED = "not_allowed"  # 표에 없는 쌍
    FORBIDDEN = "forbidden"
    CODE_REQUIRED = "code_required"
    DUPLICATE_CODE = "duplicate_code"
    USE_MANUAL = "use_manual"
    JOB_WRITING = "job_writing"
    STALE = "stale"  # 지난 일감·지난 코드·아직 안 된 시한


@dataclass(frozen=True, slots=True)
class Move:
    state: State
    orders: Orders


@dataclass(frozen=True, slots=True)
class Rejected:
    refusal: Refusal
    reason: str


# 멈춤 까닭. 이 밖의 값은 도우미가 보고한 실패 글이다.
EXISTS = "exists"  # 장부에 같은 id 줄이 이미 있어 쓰지 않았다
TWO_ROWS = "two_rows"
NOT_SEEN = "not_seen"
STOP_LABELS = {
    EXISTS: "장부에 이미 있는 코드",
    TWO_ROWS: "같은 코드 두 줄",
    NOT_SEEN: "장부에 안 보임",
}


@dataclass(frozen=True, slots=True)
class Context:
    """전이 검사에 쓰는 값. 기본값은 「권한 없음」이다."""

    can_confirm: bool = False
    can_write: bool = False
    code: str = ""  # 사건이 가져온 코드(사본 사건이면 사본에서 본 코드)
    waiting_code: str = ""  # 제안이 지금 기다리는 코드
    code_in_copy: bool = False  # `code` 가 거래처 사본에 있다
    code_in_open: bool = False  # `code` 를 다른 열린 제안이 기다린다
    stop_reason: str = ""
    job_matches: bool = False  # 결과를 보고한 일감이 제안이 든 일감이다
    job_closable: bool = False  # 일감이 대기·집힘이라 닫을 수 있다
    deadline_passed: bool = False


S, E, Ord = State, Event, Orders

_TABLE: dict[tuple[State, Event], Move] = {
    (S.PROPOSED, E.MATCH): Move(S.MATCHED, Ord.CONFIRMABLE),
    (S.PROPOSED, E.NEW): Move(S.DRAFT, Ord.WAITING),
    (S.PROPOSED, E.WRITE): Move(S.WRITING, Ord.WAITING),
    (S.DRAFT, E.MATCH): Move(S.MATCHED, Ord.CONFIRMABLE),
    (S.DRAFT, E.WRITE): Move(S.WRITING, Ord.WAITING),
    (S.DRAFT, E.REGISTER_LATER): Move(S.AWAITING_COPY, Ord.WAITING),
    (S.WRITING, E.JOB_DONE): Move(S.AWAITING_COPY, Ord.WAITING),
    (S.WRITING, E.JOB_FAILED): Move(S.STOPPED, Ord.HELD),
    (S.STOPPED, E.RESEND): Move(S.WRITING, Ord.HELD),
    (S.STOPPED, E.MANUAL): Move(S.AWAITING_COPY, Ord.HELD),
    (S.AWAITING_COPY, E.COPY_ONE): Move(S.APPLIED, Ord.WRITE),
    (S.AWAITING_COPY, E.COPY_MANY): Move(S.STOPPED, Ord.HELD),
    (S.AWAITING_COPY, E.FIX_CODE): Move(S.AWAITING_COPY, Ord.HELD),
    (S.AWAITING_COPY, E.DEADLINE): Move(S.STOPPED, Ord.HELD),
    **{(s, E.DISCARD): Move(S.DISCARDED, Ord.DROPPED) for s in OPEN},
}

_CONFIRM = frozenset({E.MATCH, E.NEW})
_WRITE = frozenset({E.WRITE, E.REGISTER_LATER, E.DISCARD, E.RESEND, E.MANUAL, E.FIX_CODE})
_TAKES_CODE = frozenset({E.MATCH, E.WRITE, E.REGISTER_LATER, E.MANUAL, E.FIX_CODE})
# 새 거래처 줄이 될 코드 — 사본·열린 제안에 없어야 한다.
_NEW_CODE = frozenset({E.WRITE, E.REGISTER_LATER})
# 사람이 장부에 넣은 코드 — 사본에 있는 것이 정상이라 열린 제안만 본다.
_IN_LEDGER = frozenset({E.MANUAL, E.FIX_CODE})

# 표에 없는 쌍 가운데 「그 일은 이미 됐다」로 답할 상태(끝 상태는 모든 사건이 그렇다).
_DONE_ALREADY: dict[Event, frozenset[State]] = {
    E.NEW: frozenset({S.DRAFT, S.WRITING, S.AWAITING_COPY, S.STOPPED}),
    E.WRITE: frozenset({S.WRITING, S.AWAITING_COPY, S.STOPPED}),
    E.REGISTER_LATER: frozenset({S.WRITING, S.AWAITING_COPY, S.STOPPED}),
    E.JOB_DONE: frozenset({S.AWAITING_COPY}),
    E.JOB_FAILED: frozenset({S.STOPPED}),
    E.RESEND: frozenset({S.WRITING, S.AWAITING_COPY}),
    E.MANUAL: frozenset({S.AWAITING_COPY}),
    E.COPY_MANY: frozenset({S.STOPPED}),
    E.DEADLINE: frozenset({S.STOPPED}),
}


def next_state(state: State, event: Event, ctx: Context) -> Move | Rejected:
    move = _TABLE.get((state, event))
    if move is None:
        if state in TERMINAL or state in _DONE_ALREADY.get(event, frozenset()):
            return Rejected(Refusal.ALREADY, f"이미 {state.label}")
        return Rejected(Refusal.NOT_ALLOWED, f"「{state.label}」 상태에서는 할 수 없습니다")
    if (event in _CONFIRM and not ctx.can_confirm) or (event in _WRITE and not ctx.can_write):
        return Rejected(Refusal.FORBIDDEN, "권한 없음")
    return _check(state, event, ctx) or move


def _check(state: State, event: Event, ctx: Context) -> Rejected | None:
    if event in _TAKES_CODE and not ctx.code:
        return Rejected(Refusal.CODE_REQUIRED, "코드를 적어 주세요")
    if event is E.FIX_CODE and ctx.code == ctx.waiting_code:
        return Rejected(Refusal.ALREADY, f"이미 코드 {ctx.code} 로 기다리는 중")
    if (event in _NEW_CODE and (ctx.code_in_copy or ctx.code_in_open)) or (
        event in _IN_LEDGER and ctx.code_in_open
    ):
        return Rejected(
            Refusal.DUPLICATE_CODE, f"코드 {ctx.code}{korean.eun(ctx.code)} 이미 있습니다"
        )
    if event is E.RESEND and ctx.stop_reason in (EXISTS, TWO_ROWS):
        return Rejected(
            Refusal.USE_MANUAL,
            f"{STOP_LABELS[ctx.stop_reason]} — 다시 보내지 않고 「직접 넣음」에 코드를 적어 주세요",
        )
    if event is E.DISCARD and state is S.WRITING and not ctx.job_closable:
        return Rejected(Refusal.JOB_WRITING, "도우미가 쓰는 중입니다. 결과를 기다립니다")
    if event in (E.JOB_DONE, E.JOB_FAILED) and not ctx.job_matches:
        return Rejected(Refusal.STALE, "지난 일감의 결과입니다")
    if event in (E.COPY_ONE, E.COPY_MANY) and ctx.code != ctx.waiting_code:
        return Rejected(Refusal.STALE, "지금 기다리는 코드가 아닙니다")
    if event is E.DEADLINE and not ctx.deadline_passed:
        return Rejected(Refusal.STALE, "시한이 아직 남았습니다")
    return None


_CODE = re.compile(r"(.*?)([0-9]+)")


def suggest_code(codes: Iterable[str]) -> str:
    """있는 코드가 모두 같은 「접두+숫자」면 최대값+1(자릿수 유지), 아니면 빈칸."""
    found = [_CODE.fullmatch(c.strip()) for c in codes if c.strip()]
    parts = [(m[1], m[2]) for m in found if m]
    if not parts or len(parts) < len(found) or len({prefix for prefix, _ in parts}) > 1:
        return ""
    prefix, digits = max(parts, key=lambda p: int(p[1]))
    return f"{prefix}{int(digits) + 1:0{len(digits)}d}"
