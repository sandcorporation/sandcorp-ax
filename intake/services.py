"""확인할 건 틀의 일: 붙여넣기 → 건별 초안 → 확인·보류·버림·되살림 → 원장."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime, timedelta
from statistics import median
from typing import Any, cast

from django.contrib.auth.models import AbstractBaseUser
from django.db import transaction
from django.db.models import CharField
from django.http import QueryDict
from django.utils import timezone
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.principal import Principal

from intake import ai, flows
from intake.card_hooks import card_changed
from intake.models import Handoff, LedgerEntry, Message, Paste


class AlreadyDecided(Exception):
    pass


RESENT_WITHIN = timedelta(minutes=1)
"""같은 사람이 같은 값을 이 안에 다시 보내면 두 번 누른 것으로 본다(#395)."""


def sent_mark(message_id: str, post: QueryDict) -> str:
    """그 건에 보낸 폼 값의 지문 — 원장 줄 `data["sent"]` 에 남긴다."""
    values = sorted((k, v) for k, v in post.lists() if k != "csrfmiddlewaretoken")
    text = json.dumps([message_id, values], ensure_ascii=False)
    return hashlib.sha256(text.encode()).hexdigest()


def sent_before(action: str, by: AbstractBaseUser, mark: str) -> LedgerEntry | None:
    """방금 이 사람이 같은 폼으로 남긴 원장 줄."""
    return LedgerEntry.objects.filter(
        action=action, actor_id=by.pk, at__gte=now() - RESENT_WITHIN, data__sent=mark
    ).first()


def mark_sent(action: str, by: AbstractBaseUser, extra: dict[str, str], **where: Any) -> None:
    """방금 남긴 원장 줄(`where` 의 것 중 마지막)에 보낸 폼의 지문을 적는다."""
    entry = (
        LedgerEntry.objects.filter(action=action, actor_id=by.pk, **where)
        .order_by("-at", "-pk")
        .first()
    )
    if entry is not None:
        entry.data = {**entry.data, **extra}
        entry.save(update_fields=["data"])


_DECISIONS = {
    "confirm": (Message.State.CONFIRMED, LedgerEntry.Action.CONFIRMED),
    "hold": (Message.State.HELD, LedgerEntry.Action.HELD),
    "skip": (Message.State.SKIPPED, LedgerEntry.Action.SKIPPED),
}


def resent(message_id: str, action: str, post: QueryDict, by: AbstractBaseUser) -> bool:
    """방금 이 사람이 같은 값으로 정한 건인가 — 그러면 첫 요청의 결과를 알린다(#395)."""
    if action not in _DECISIONS:
        return False
    state, done = _DECISIONS[action]
    return (
        Message.objects.filter(pk=message_id, state=state).exists()
        and sent_before(done, by, sent_mark(message_id, post)) is not None
    )


@transaction.atomic
def receive_paste(
    text: str,
    by: AbstractBaseUser | None,
    flow: flows.Flow,
    *,
    source: str = Paste.Source.PASTE,
    extra: Mapping[str, Any] | None = None,
) -> Paste:
    """그 업무가 글을 건마다 나눠 초안을 만든다. DB 업무면 지금 정의를 묶음에 남긴다.

    메일로 받은 건은 `by` 가 없고(`pasted_by` 빈 값), `extra` 를 초안마다 덮어 둔다(보낸 이 등).
    """
    by_id = by.pk if by is not None else None
    paste = Paste.objects.create(
        text=text, pasted_by_id=by_id, flow=flow.key, spec=dict(flow.spec), source=source
    )
    made = flow.drafts(text, timezone.localdate(paste.pasted_at).isoformat())
    for i, (original, draft) in enumerate(made):
        message = Message(paste=paste, position=i, text=original, draft={**draft, **(extra or {})})
        message.reading = flow.reading_state
        flows.save_draft(message)
    LedgerEntry.objects.create(
        at=paste.pasted_at,
        action=LedgerEntry.Action.PASTED,
        actor_id=by_id,
        paste=paste,
        data={"chars": len(text), "messages": len(made), "source": source},
    )
    return paste


def check_card(message: Message, post: QueryDict) -> None:
    """카드 폼이 초안을 바꾸기 전에 지나는 한 자리(건을 잠근 채 부른다). 정한 건이면
    `AlreadyDecided`, 읽는 중이라 잠겼거나 폼이 본 초안이 지금과 다르면 `flows.Stale`. 판을 싣지
    않는 폼(Slack 확인은 지금 초안에서 만든다)은 견주지 않는다."""
    if message.state not in Message.OPEN:
        raise AlreadyDecided(message.state)
    if message.reading in Message.BUSY:
        raise flows.Stale
    seen = post.get("draft-version")
    if seen and seen != flows.version(message):
        raise flows.Stale


@transaction.atomic
def rework(
    message_id: str, post: QueryDict, action: str, principal: Principal | None = None
) -> bool:
    """확인 말고 초안만 고치는 카드 폼(줄 더하기·거래처 단추). 흐름이 맡지 않으면 False.
    `principal` 은 흐름이 AI 일감을 걸 때의 요청자."""
    message = Message.objects.select_for_update().get(pk=message_id)
    check_card(message, post)
    if not flows.of(message).rework(message, post, action, principal):
        return False
    card_changed(message)
    return True


@transaction.atomic
def by_hand(message_id: str, by: AbstractBaseUser) -> None:
    """읽는 중인 건을 손으로 채운다 — 늦게 온 답은 버린다. 이미 읽기가 끝났으면 그대로."""
    message = Message.objects.select_for_update().get(pk=message_id)
    if message.state not in Message.OPEN:
        raise AlreadyDecided(message.state)
    if message.reading not in Message.BUSY:
        return
    message.reading, message.reading_why = Message.Reading.MANUAL, ""
    message.save(update_fields=["reading", "reading_why"])
    ai.ready(message.paste, [message.pk])


@transaction.atomic
def confirm(
    message_id: str, post: QueryDict, by: AbstractBaseUser, *, via: str = "web"
) -> flows.Confirmed:
    """확인: 빈 칸이 있으면 흐름이 `flows.Missing` 을 낸다. 원장 줄에 어느 문으로 왔는지(`via`).

    엑셀 쓰기 일감·카드 갱신까지 함께 하려면 `intake.confirming.confirm` 을 쓴다.
    """
    message = Message.objects.select_for_update().select_related("paste").get(pk=message_id)
    check_card(message, post)
    check_missed([message], post)
    result = flows.of(message).confirm(message, post, by)
    message.state, message.decided_at, message.decided_by_id = (
        Message.State.CONFIRMED,
        now(),
        by.pk,
    )
    flows.save_draft(message)
    flows.of(message).on_confirm(message, by)
    _close_held(message, by)
    for h in result.handoffs:
        # `customer` 는 표시 줄 「이름 · …」이라 앞이 이름이다.
        name = "" if result.new_customer else h.customer.split(" · ")[0]
        _hand_off(message, h, name=name, at=message.decided_at)
    LedgerEntry.objects.create(
        at=message.decided_at,
        action=LedgerEntry.Action.CONFIRMED,
        actor_id=by.pk,
        paste_id=message.paste_id,
        message=message,
        data={
            **result.data,
            "writes": result.writes,
            "done": result.done,
            "handoffs": [{"to": h.to, "reason": h.reason} for h in result.handoffs],
            "via": via,
            "sent": sent_mark(message_id, post),
        },
    )
    return result


def missed_at_end(closing: Sequence[Message]) -> list[str]:
    """`closing` 을 한꺼번에 끝내면 묶음이 끝나는 글들의, 빠진 건일 수 있는 줄(#458·#460).
    다른 열린 건이 남는 글은 빼고 본다."""
    ids = [m.pk for m in closing]
    ended = {m.paste_id: m for m in closing}
    lines: list[str] = []
    for paste in Paste.objects.filter(pk__in=ended).order_by("pasted_at", "pk"):
        if not Message.objects.filter(paste=paste, state__in=Message.OPEN).exclude(pk__in=ids):
            lines += flows.of(ended[paste.pk]).missed(paste)
    return lines


def check_missed(closing: Sequence[Message], post: QueryDict | None) -> None:
    """이 건들로 묶음이 끝나는데 빠진 건일 수 있는 줄이 남았으면, 화면이 보인 그 줄들을 봤다는
    값이 있어야 한다. 줄이 달라졌으면 다시 보인다."""
    pastes = Paste.objects.select_for_update().filter(pk__in=[m.paste_id for m in closing])
    list(pastes.order_by("pk"))  # 마지막 두 건을 함께 끝내지 않게
    lines = missed_at_end(closing)
    # 카드의 거래처 폼에는 주문 폼의 같은 칸이 함께 실려 온다(ax.js) — 하나라도 맞으면 봤다
    seen = post.getlist(flows.SEEN_MISSED) if post is not None else []
    if lines and flows.digest(lines) not in seen:
        raise flows.Missing([{"field": flows.SEEN_MISSED, "msg": "남은 줄 확인"}])


def _step(
    message_id: str,
    by: AbstractBaseUser,
    *,
    from_: tuple[str, ...],
    to: str,
    action: str,
    post: QueryDict | None = None,
    closing: bool = False,  # 직원이 건을 끝낸다 — `check_missed` 를 지난다
) -> None:
    if to == Message.State.SKIPPED:  # 버리기도 확인과 같은 차례(흐름의 제안 → 건)로 잠근다
        peek = Message.objects.select_related("paste").get(pk=message_id)
        flows.of(peek).lock_confirm(message_id)
    message = Message.objects.select_for_update().get(pk=message_id)
    if message.state not in from_:
        raise AlreadyDecided(message.state)
    if message.reading in Message.BUSY:  # 읽는 중인 카드는 손으로 채우기 말고는 잠긴다
        raise flows.Stale
    if closing:
        check_missed([message], post)
    decided = to in (Message.State.CONFIRMED, Message.State.SKIPPED)
    message.state = to
    message.decided_at, message.decided_by_id = (now(), by.pk) if decided else (None, None)
    message.save(update_fields=["state", "decided_at", "decided_by"])
    LedgerEntry.objects.create(
        action=action,
        actor_id=by.pk,
        paste_id=message.paste_id,
        message=message,
        data={} if post is None else {"sent": sent_mark(message_id, post)},
    )
    if decided:
        _close_held(message, by)
    if to == Message.State.SKIPPED:
        flows.of(message).on_skip(message, by)
    card_changed(message)


def _close_held(message: Message, by: AbstractBaseUser) -> None:
    """보류했던 건을 확인·버리면 그 건의 보류 넘길 일도 처리함."""
    Handoff.objects.filter(message=message, to=Handoff.HELD, done_at=None).update(
        done_at=message.decided_at, done_by_id=by.pk
    )


@transaction.atomic
def skip(message_id: str, by: AbstractBaseUser, post: QueryDict | None = None) -> None:
    """버림 — 확인할 건에서 빠지고 묶음의 「버림 n」에서 되살릴 수 있다. 버리는 건의 고친 값은
    남기지 않으므로 폼의 판도 견주지 않는다."""
    _step(
        message_id,
        by,
        from_=Message.OPEN,
        to=Message.State.SKIPPED,
        action=LedgerEntry.Action.SKIPPED,
        post=post,
        closing=True,
    )


@transaction.atomic
def drop(message_id: str, by: AbstractBaseUser) -> None:
    """흐름이 건을 버린다 — 확인했지만 아직 쓰지 않은 건도(부른 쪽이 그 확인 결과를 치운다)."""
    _step(
        message_id,
        by,
        from_=(*Message.OPEN, Message.State.CONFIRMED),
        to=Message.State.SKIPPED,
        action=LedgerEntry.Action.SKIPPED,
    )


@transaction.atomic
def hold(message_id: str, by: AbstractBaseUser, post: QueryDict | None = None) -> None:
    """보류 — 확인할 건에 남아 나중에 확인한다. 카드 폼이 오면 확인과 같은 규칙으로 판을 견주고
    고친 값을 초안에 남긴다(#394)."""
    if post is not None and "draft-version" in post:
        state = Message.objects.select_for_update().get(pk=message_id).state
        if state != Message.State.PENDING:  # `check_card` 는 보류한 건의 카드를 받는다
            raise AlreadyDecided(state)
        rework(message_id, post, "keep")
    _step(
        message_id,
        by,
        from_=(Message.State.PENDING,),
        to=Message.State.HELD,
        action=LedgerEntry.Action.HELD,
        post=post,
    )
    message = Message.objects.select_related("paste").get(pk=message_id)
    flow = flows.of(message)
    title = flow.title(flows.Card(message, message.draft))  # 목록 줄 제목과 같은 규칙
    note = flows.HandoffNote(
        Handoff.HELD,
        "" if title in flows.UNNAMED else title,
        flow.headline(message),
        "확인 전에 보류",
    )
    # 제목은 거래처 후보일 수 있어 이름은 보낸 사람으로만 잇는다.
    _hand_off(message, note, name=str(message.draft.get("sender") or ""), at=now())


def _hand_off(message: Message, note: flows.HandoffNote, *, name: str, at: datetime) -> None:
    """넘길 일을 만드는 한 곳. 거래처 코드는 건 코드가 먼저고, 없으면 `name` 이 사본의 한 곳일 때
    그 코드. 넘길 곳·거래처 이름·까닭은 칸 길이로 자른다(추가 칸 값·이어 붙인 경고는 길 수 있다)."""
    Handoff.objects.create(
        message=message,
        at=at,
        to=note.to[: _length("to")],
        customer=note.customer[: _length("customer")],
        customer_code=message.customer_code or (flows.customer_named(name) if name else ""),
        text=note.text,
        reason=note.reason[: _length("reason")],
    )


def _length(name: str) -> int:
    return cast("CharField[str, str]", Handoff._meta.get_field(name)).max_length or 0


@transaction.atomic
def mark_handoff_done(handoff_id: int, by: AbstractBaseUser) -> None:
    """넘길 일 처리함 표시(이미 표시한 것은 그대로)."""
    Handoff.objects.filter(pk=handoff_id, done_at=None).update(done_at=now(), done_by_id=by.pk)


def reopen_handoff(handoff_id: int) -> None:
    """처리함 표시를 되돌린다(표시 안 한 것은 그대로)."""
    Handoff.objects.filter(pk=handoff_id).exclude(done_at=None).update(done_at=None, done_by=None)


@transaction.atomic
def restore(message_id: str, by: AbstractBaseUser) -> None:
    """버린 건을 확인할 건으로 되살린다."""
    _step(
        message_id,
        by,
        from_=(Message.State.SKIPPED,),
        to=Message.State.PENDING,
        action=LedgerEntry.Action.RESTORED,
    )
    message = Message.objects.select_related("paste").get(pk=message_id)
    flows.of(message).on_restore(message)


# ── 건당 확인 시간 ───────────────────────────────────────────────────────────────────────


def seconds_per_message(paste: Paste) -> float | None:
    """(붙여넣기 ~ 마지막 확인) ÷ 확인한 건수, 원장 시각으로.

    버린 건은 세지 않고, 보류했던 건은 확인된 시점에 센다. 아직 남은 건이 있으면 None.
    """
    messages = list(paste.messages.exclude(state=Message.State.SKIPPED))
    if not messages or any(m.state != Message.State.CONFIRMED for m in messages):
        return None
    pasted = LedgerEntry.objects.filter(paste=paste, action=LedgerEntry.Action.PASTED).first()
    last = (
        LedgerEntry.objects.filter(
            paste=paste, action=LedgerEntry.Action.CONFIRMED, message__in=messages
        )
        .order_by("at")
        .last()
    )
    if pasted is None or last is None:
        return None
    return (last.at - pasted.at).total_seconds() / len(messages)


def median_seconds_per_message(pastes: Iterable[Paste] | None = None) -> float | None:
    """문맥 테넌트의 다 끝난 묶음들(`pastes`, 기본 전부)의 건당 확인 시간 중앙값."""
    chosen = Paste.objects.all() if pastes is None else pastes
    values = [v for p in chosen if (v := seconds_per_message(p)) is not None]
    return median(values) if values else None
