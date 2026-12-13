"""건 → Slack 카드 모양(`intake.slack_card`)의 재료. 흐름·원장·쓰기 상태를 읽는다.

- `case_of`: 확인 필요·보류·확인됨·버림 건 카드의 `Case`(거래처·원문 보낸 사람·품목 줄·배송일·
  빈 칸 수·누가·언제, 업무 이름·메일 제목, 웹과 같은 확인 단추 글·처리 종류).
  보류는 `decided_by` 가 비어 있어 원장의 마지막 보류 줄에서 읽는다.
- `write_shape`: 엑셀 쓰기 실패·불일치 카드. 문제가 없던 건·답장 쓰기는 None.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from connector import writes
from connector.models import Write
from intake import flows, slack_card
from intake.models import LedgerEntry, Message

EXCEL = Write.Target.EXCEL  # 답장(`MAIL_REPLY`) 쓰기는 엑셀 쓰기 카드에 그리지 않는다
PROBLEMS = (Write.Status.FAILED, Write.Status.MISMATCH)
RESOLVED = (Write.Status.DONE, Write.Status.MANUAL)
RESENDING = "다시 보내는 중"


def person(user: object) -> str:
    """화면·카드에 보일 이름: 전체 이름, 없으면 메일 앞부분."""
    full = user.get_full_name() if hasattr(user, "get_full_name") else ""
    return str(full or (getattr(user, "email", "") or "").split("@")[0])


def _decision(message: Message) -> tuple[str, datetime | None]:
    if message.state == Message.State.HELD:
        entry = (
            LedgerEntry.objects.filter(message=message, action=LedgerEntry.Action.HELD)
            .select_related("actor")
            .order_by("-at", "-id")
            .first()
        )
        if entry is None:
            return "", None
        return (person(entry.actor) if entry.actor else ""), entry.at
    if message.state in (Message.State.CONFIRMED, Message.State.SKIPPED):
        by = message.decided_by
        return (person(by) if by else ""), message.decided_at
    return "", None


def case_of(message: Message) -> slack_card.Case:
    flow = flows.of(message)
    card = flows.Card(message, message.draft)
    by, at = _decision(message)
    open_ = message.state in Message.OPEN
    miss = [m for m in flow.missing(message) if m["field"] != flows.SCREEN] if open_ else []
    screen = tuple(flow.screen_marks(message)) if open_ else ()
    return slack_card.Case(
        state=str(message.state),
        customer=flow.customer(card),
        items=flow.items(card),
        received_at=message.paste.pasted_at,
        missing=len(miss),
        missing_names=tuple(dict.fromkeys(str(m["msg"]).split(" (")[0] for m in miss)),
        by=by,
        at=at,
        ok_label=flow.ok_label(card),
        kind=flow.kind_label(card),
        sender=flow.sender(card),
        delivery=flow.delivery(card),
        flow=flow.label,
        subject=flows.mail_subject(message),
        screen=screen,
        notices=tuple(f"{a.title} {a.body}" for a in flow.notices(message)) if open_ else (),
    )


Problem = Literal["failed", "mismatch"]


def _last_problem(message: Message) -> Problem | None:
    entry = (
        LedgerEntry.objects.filter(
            message=message,
            action__in=(LedgerEntry.Action.WRITE_FAILED, LedgerEntry.Action.WRITE_MISMATCH),
        )
        .order_by("-at", "-id")
        .first()
    )
    if entry is None:
        return None
    return "failed" if entry.action == LedgerEntry.Action.WRITE_FAILED else "mismatch"


def write_shape(message: Message) -> slack_card.Shape | None:
    """엑셀 쓰기 카드: 지금 실패·불일치면 그 이유, 다시 보내는 중이면 그 말, 풀렸으면 「해결됨」."""
    write = Write.objects.select_related("job").filter(message=message, target=EXCEL).first()
    if write is None:
        return None
    subject = flows.label_of(message)
    if write.status in PROBLEMS:
        now_: Problem = "failed" if write.status == Write.Status.FAILED else "mismatch"
        return slack_card.write_card(subject, now_, writes.reason(write))
    last = _last_problem(message)
    if last is None:
        return None
    if write.status in RESOLVED:
        return slack_card.write_card(subject, last, "", resolved=True)
    return slack_card.write_card(subject, last, RESENDING)
