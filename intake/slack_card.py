"""Slack 카드 모양: 건의 현재 상태 → 카드 글·단추(순수 함수, DB·네트워크 없음).

- `case_card`: 확인 필요·보류·확인됨·버림 건 카드. 빈 칸이 있으면 [확인] 대신 [웹에서 채우기].
  첫 줄 아래 업무 이름(메일 건은 메일 제목도) 줄. 배송일이 있는 흐름은 품목 아래 배송일 줄
  (없으면 「배송일 미정」). 새 거래처 제안에 묶인 건은 상태 줄 위에 거래처 부분(요약과
  [같음]·[장부에 쓰기])이 붙는다.
- `press`: 상태 × 단추 전이표 — 누른 단추에 할 일, 본인에게 보일 말, 뒤 카드.
- `purged_card`: 보관 기한이 지나 내용을 지운 건 — 고객·본문 조각·단추 없이 한 줄.
- `write_card`·`limit_card`: 엑셀 쓰기 실패·불일치, AI 한도 알림.
- `blocks`: 카드 → Slack 블록 JSON(앱 쪽 자료). 전송은 kit `slack` 이 한다.

빈 칸 수는 `Flow.missing` 에서 받는다(애매 칸·AI 후보만 있는 칸도 빈 칸).
확인 단추 글·처리 종류는 웹과 같은 `Flow.ok_label`·`Flow.kind_label` 에서 받는다. 단추 글이
「확인」이 아닌 건(주문 아님·변경·취소 등)만 카드에 처리 종류 줄을 넣고, 확인됨에 단추 글을 붙인다.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any, Literal

from django.utils import timezone

from accounts.money import LIMIT_STOPS

Button = Literal["confirm", "hold", "fill", "screen", "open", "same", "write"]
Effect = Literal["confirm", "hold", "fill", "already"]

LABELS: dict[str, str] = {
    "confirm": "확인",
    "hold": "넘길 일로 보류",  # 웹 확인함 단추와 같은 말
    "fill": "웹에서 채우기",
    "screen": "화면에서 확인",
    "open": "웹에서 열기",
    "same": "같음",
    "write": "장부에 쓰기",
}
LINK_BUTTONS = ("fill", "screen", "open")  # 웹으로 가는 단추(url)
STATES = {"pending": "확인 필요", "held": "보류", "confirmed": "확인됨", "skipped": "버림"}
NO_CUSTOMER = "거래처 미정"
NO_DELIVERY = "배송일 미정"
SHOWN_ITEMS = 3
FILL_ON_WEB = "웹에서 채우세요"
CHECK_ON_WEB = "웹에서 확인하세요"
CASE_PREFIX = "ax"  # 건 카드의 kit 카드 종류 접두사


@dataclass(frozen=True)
class CustomerPart:
    """카드의 거래처 부분: 제안(`head`)과 한 줄 설명, 덧붙는 줄, 거래처 단추 하나."""

    head: str = ""
    detail: str = ""
    notes: Sequence[str] = ()
    button: Literal["same", "write"] | None = None


@dataclass(frozen=True)
class Case:
    """카드에 그릴 건의 현재 모습. `by`·`at` 은 보류·확인·버림한 사람 이름과 시각."""

    state: str
    customer: str
    items: Sequence[str]
    received_at: datetime
    missing: int = 0
    missing_names: Sequence[str] = ()  # 빈 칸 이름 — 있으면 상태 줄이 어느 칸인지 말한다
    by: str = ""
    at: datetime | None = None
    ok_label: str = LABELS["confirm"]
    kind: str = ""
    sender: str = ""  # 원문 보낸 사람 — 거래처 미정일 때 첫 줄에 함께
    delivery: str | None = None  # 배송일 표기, 빈 글은 미정. None 은 배송일 없는 흐름(줄 없음)
    flow: str = ""  # 업무 이름 — 한 채널에 여러 업무 건이 올라온다
    subject: str = ""  # 메일로 받은 건의 메일 제목
    proposal: CustomerPart | None = None  # 거래처 부분(없으면 줄·단추 없음)
    screen: Sequence[str] = ()  # 화면에서만 확인하는 표시 — 있으면 [확인] 대신 [화면에서 확인]
    notices: Sequence[str] = ()  # 초안 값에 담기지 않은 것을 알리는 줄

    @property
    def special(self) -> bool:
        """확인하면 보통 확인과 다르게 닫히는 건(단추 글이 「확인」이 아님)."""
        return self.ok_label != LABELS["confirm"]


@dataclass(frozen=True)
class Shape:
    """카드 하나: 글 줄(Slack mrkdwn), 상태 줄, 단추."""

    lines: tuple[str, ...]
    buttons: tuple[Button, ...] = ()
    status: str = ""
    confirm_label: str = LABELS["confirm"]


@dataclass(frozen=True)
class Step:
    """단추를 눌렀을 때: 할 일, 본인에게만 보일 말(없으면 빈 글), 뒤 카드."""

    effect: Effect
    reply: str
    card: Shape


def escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _time(at: datetime) -> str:
    return f"{timezone.localtime(at):%m-%d %H:%M}"


def _status(case: Case) -> str:
    head = STATES[case.state]
    if case.state == "confirmed" and case.special:
        head = f"{head}({case.ok_label})"
    parts = [head]
    if case.state != "pending":
        parts += [p for p in (case.by, case.at and _time(case.at)) if p]
    if case.state in ("pending", "held") and case.missing:
        names = "·".join(case.missing_names)
        parts.append(f"빈 칸 {case.missing}" + (f"({names})" if names else ""))
    return " · ".join(parts)


def _buttons(case: Case) -> tuple[Button, ...]:
    """거래처 단추가 있으면 맨 앞에 — 거래처를 정하기 전의 [웹에서 채우기]는 뺀다."""
    own = _case_buttons(case)
    part = case.proposal
    if part is None or part.button is None:
        return own
    return (part.button, *(tuple(b for b in own if b not in ("fill", "screen")) or ("open",)))


def _case_buttons(case: Case) -> tuple[Button, ...]:
    first: Button = "fill" if case.missing else "screen" if case.screen else "confirm"
    # 「화면에서 확인」과 「웹에서 열기」는 같은 곳이라 하나만 둔다
    rest: tuple[Button, ...] = () if first == "screen" else ("open",)
    if case.state == "pending":
        return (first, "hold", *rest)
    if case.state == "held":
        return (first, *rest)
    return ()


def _who(case: Case) -> str:
    if case.customer:
        return case.customer
    return f"{NO_CUSTOMER} · {case.sender}" if case.sender else NO_CUSTOMER


def _about(case: Case) -> list[str]:
    """업무 이름 · 메일 제목 한 줄(둘 다 없으면 줄 없음)."""
    text = " · ".join(escape(p) for p in (case.flow, case.subject) if p)
    return [text] if text else []


def _delivery(day: str) -> str:
    return f"배송일 {escape(day)}" if day else NO_DELIVERY


def _customer(part: CustomerPart | None) -> list[str]:
    if part is None:
        return []
    head = [f"거래처: *{escape(part.head)}*"] if part.head else []
    if head and part.detail:
        head = [f"{head[0]} — {escape(part.detail)}"]
    return [*head, *(escape(n) for n in part.notes)]


def _card(case: Case, status: str, buttons: tuple[Button, ...]) -> Shape:
    items = [escape(i) for i in case.items[:SHOWN_ITEMS]]
    if (rest := len(case.items) - SHOWN_ITEMS) > 0:
        items.append(f"외 {rest}")
    kind = [escape(case.kind)] if case.special and case.kind else []
    delivery = [] if case.delivery is None else [_delivery(case.delivery)]
    shown = escape(status)  # 알림용 글도 Slack 이 mrkdwn 으로 읽는다
    lines = (
        f"*{escape(_who(case))}*",
        *_about(case),
        *kind,
        *items,
        *delivery,
        *([escape("표시: " + " · ".join(case.screen))] if case.screen else []),
        *(escape(n) for n in case.notices),
        *_customer(case.proposal),
        shown,
        f"받은 시각 {_time(case.received_at)}",
    )
    return Shape(lines, buttons, shown, case.ok_label)


def case_card(case: Case) -> Shape:
    return _card(case, _status(case), _buttons(case))


def already_card(case: Case) -> Shape:
    """이미 결정된 건에 단추가 눌림: 「이미 <상태>(이름)」, 남은 단추는 현재 상태대로."""
    who = f"({case.by})" if case.by else ""
    when = f" · {_time(case.at)}" if case.at else ""
    return _card(case, f"이미 {STATES[case.state]}{who}{when}", _buttons(case))


PURGED = "보관 기간이 지나 내용을 지웠습니다"


def purged_card() -> Shape:
    return Shape((PURGED,), (), PURGED)


def press(case: Case, button: Button, *, by: str, at: datetime) -> Step:
    """상태 × 단추 전이표. 「확인」은 저장된 초안 그대로 — 빈 칸이 있으면 웹으로 보낸다."""
    if case.state in ("confirmed", "skipped") or (case.state, button) == ("held", "hold"):
        return Step("already", "", already_card(case))
    if button == "confirm":
        if case.missing or case.screen:
            return Step("fill", FILL_ON_WEB if case.missing else CHECK_ON_WEB, case_card(case))
        return Step("confirm", "", case_card(replace(case, state="confirmed", by=by, at=at)))
    if button == "hold":
        return Step("hold", "", case_card(replace(case, state="held", by=by, at=at)))
    raise ValueError(button)  # 웹으로 가는 단추는 Slack 이 콜백하지 않는다


def write_card(
    subject: str, problem: Literal["failed", "mismatch"], reason: str, *, resolved: bool = False
) -> Shape:
    """엑셀 쓰기 실패·불일치: 「<문제>: <건> · <이유>」 + [웹에서 열기]. 풀리면 「해결됨」."""
    head = "엑셀 쓰기 실패" if problem == "failed" else "엑셀 불일치"
    tail = "해결됨" if resolved else reason
    status = f"{head}: {subject} · {tail}"
    return Shape((escape(status),), ("open",), status)


LIMIT_OVER = "월 AI 한도를 넘었습니다"  # 웹 경고·관리자 메일과 같은 말
LIMIT_NEAR = "넘으면 AI가 글을 읽지 않으니 웹에서 한도를 확인하세요."


def limit_card(percent: Literal[80, 100], month: str, *, cost: str, limit: str) -> Shape:
    """AI 월 한도 알림 + [웹에서 열기](한도를 바꾸는 설정).

    80% 는 지금 비용·한도, 100% 는 멈추는 것.

    `cost`·`limit` 은 화면과 같은 표기(`$1,234.50`·「한도 없음」)로 받는다."""
    if percent < 100:
        status = f"월 AI 사용 80% · {month}"
        detail = f"이번 달 AI 비용 {cost} · 한도 {limit}. {LIMIT_NEAR}"
    else:
        status = f"{LIMIT_OVER} · {month}"
        detail = LIMIT_STOPS
    return Shape((escape(status), escape(detail)), ("open",), status)


def backlog_card(more: int) -> Shape:
    """다시 연결 뒤 카드로 다 보내지 않은 확인 대기 건 수 + [웹에서 열기]."""
    status = f"확인 필요 외 {more}건은 웹에서"
    return Shape((escape(status),), ("open",), status)


def status_line(card: Shape) -> str:
    return card.status


def blocks(
    card: Shape, *, case_id: str, web_url: str, prefix: str = CASE_PREFIX
) -> list[dict[str, Any]]:
    """카드 → Slack 블록. 확인·보류·거래처 단추 값은 건 id, 웹 단추는 `web_url` 로 간다.

    `action_id` 는 kit 꼴 `<카드 종류 접두사>:<단추>` — 접두사로 kit 가 처리기를 찾는다."""
    out: list[dict[str, Any]] = [
        {"type": "section", "text": {"type": "mrkdwn", "text": "\n".join(card.lines)}}
    ]
    if card.buttons:
        out.append(
            {
                "type": "actions",
                "elements": [_button(card, b, case_id, web_url, prefix) for b in card.buttons],
            }
        )
    return out


def _button(card: Shape, button: Button, case_id: str, web_url: str, prefix: str) -> dict[str, Any]:
    label = card.confirm_label if button == "confirm" else LABELS[button]
    element: dict[str, Any] = {
        "type": "button",
        "action_id": f"{prefix}:{button}",
        "text": {"type": "plain_text", "text": label},
    }
    if button in LINK_BUTTONS:
        element["url"] = web_url
    else:
        element["value"] = case_id
    return element
