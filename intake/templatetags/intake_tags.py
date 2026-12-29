from __future__ import annotations

from typing import Any

from django import template

from accounts import korean, money
from connector.models import Write
from intake.slack_cases import person as _person

register = template.Library()


@register.filter
def get(mapping: dict[Any, Any] | None, key: Any) -> Any:
    if not mapping:
        return None
    return mapping.get(key, mapping.get(str(key)))


@register.filter
def without_subject(text: str, mail: Any) -> str:
    """원문 상자에 보일 글 — 메일 제목은 머리 줄에 이미 있어 본문 앞에 붙은 제목 줄을 뗀다."""
    subject = getattr(mail, "subject", "")
    lead = f"{subject}\n\n"
    return text[len(lead) :] if subject and str(text).startswith(lead) else text


@register.filter
def seconds(value: float | None) -> str:
    if value is None:
        return "—"
    minutes, sec = divmod(round(value), 60)
    return f"{minutes}분 {sec}초" if minutes else f"{sec}초"


register.filter("usd", money.usd)


@register.filter
def person(user: Any) -> str:
    """사람 표기 — 화면마다 같게(전체 이름, 없으면 메일 앞부분)."""
    return _person(user) if user else ""


@register.filter
def euro(word: str) -> str:
    """「경리」→「경리로」, 「상담팀」→「상담팀으로」."""
    return f"{word}{korean.ro(word)}"


@register.simple_tag
def row_rule(state: str, flags: Any) -> str:
    """확인할 건 줄의 왼쪽 색 줄: 위험 표시 danger, 보류·주의 warn(글은 배지가 한다)."""
    tones = {f.tone for f in flags or ()}
    if "danger" in tones:
        return "ax-rule--danger"
    if state == "held" or "warning" in tones:
        return "ax-rule--warn"
    return ""


@register.inclusion_tag("intake/_case_steps.html")
def case_steps(message: Any, write: Any, reply: Any) -> dict[str, Any]:
    """받음 → 확인 → 장부 쓰기 → 답장. 지금 건 상태에서 읽기만 한다(쓰기·상태 변경 없음)."""
    ledger = (
        Write.objects.filter(message=message)
        .exclude(target=Write.Target.MAIL_REPLY)
        .order_by("-updated_at", "-pk")
        .first()
    )
    ledger_done = ledger is None or ledger.status in (Write.Status.DONE, Write.Status.MANUAL)
    ledger_bad = ledger is not None and ledger.status in (
        Write.Status.FAILED,
        Write.Status.MISMATCH,
    )
    sent = reply is not None and reply.sent_at is not None
    steps = [
        {"key": "받음", "when": message.paste.pasted_at, "text": "", "state": "done"},
        {"key": "확인", "when": message.decided_at, "text": "", "state": "done"},
        {
            "key": "장부 쓰기",
            "when": None,
            "text": "해당 없음" if ledger is None else ledger.get_status_display(),
            "state": "none"
            if ledger is None
            else ("done" if ledger_done else "fail" if ledger_bad else "wait"),
        },
        {
            "key": "답장",
            "when": reply.sent_at if sent else None,
            "text": "" if sent else ("해당 없음" if write is None else write.get_status_display()),
            "state": "none" if write is None else ("done" if sent else "wait"),
        },
    ]
    pending = [i for i, s in enumerate(steps) if s["state"] in ("wait", "fail")]
    current = pending[0] if pending else max(i for i, s in enumerate(steps) if s["state"] == "done")
    for i, s in enumerate(steps):
        s["current"] = i == current
    return {"steps": steps}
