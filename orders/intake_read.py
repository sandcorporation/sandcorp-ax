"""접수한 주문 글을 워커 일감으로 읽는다: 건 읽기(묶음마다) → 품목 읽기(건마다).

접수는 원문 전체를 담은 빈 건 하나만 남긴다. 건 읽기가 끝나면 한 트랜잭션에서 그 빈 건을 첫
건으로 채우고 나머지 건과 건별 품목 일감을 만든다. 답은 건이 아직 읽는 중일 때만 반영한다 — 손으로
채우기를 누른 건에 늦게 온 답은 버린다. 일감이 다시 돌아도 끝난 호출은 다시 부르지 않는다
(`Trail.job`).

일감 payload 에는 묶음·건 id 만 싣는다 — 글은 싣지 않는다.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from django.db import transaction
from django.utils import timezone
from sandcorp_kit.ai.models import AiRun
from sandcorp_kit.core import outbox
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.models import Outbox
from sandcorp_kit.core.principal import Principal

from intake import ai, flows
from intake.models import FlowSettings, MailHead, Message, Paste
from orders import context, judge, pipeline, reading, services
from orders import draft as drafting
from orders.check import Received

TOPIC_CASE = "orders.read.case"
TOPIC_ITEMS = "orders.read.items"
ATTEMPTS = 3

OFF = "AI가 꺼져 있습니다."
JOB_FAILED = "읽는 일감이 실패했습니다."
NO_ITEMS = "품목을 읽지 못했습니다."
SKIPPED = {"customer": "거래처", "item": "품목", "qty": "수량"}  # 「AI가 하지 않는 일」
_EXTRA = ("subject", "manual")  # 접수 때 초안에 덮어 둔 메일 값 — 읽은 초안에도 남긴다


def queue(paste: Paste, principal: Principal) -> None:
    """접수한 묶음의 건 읽기 일감(부른 쪽 트랜잭션). AI 를 끄면 바로 손으로 채울 카드가 된다."""
    if not FlowSettings.current(paste.flow).ai_enabled:
        for message in paste.messages.all():
            _fail(message, OFF)
        ai.ready(paste)
        return
    _enqueue(TOPIC_CASE, {"paste": paste.pk}, principal, key=paste.pk)


def _enqueue(topic: str, payload: dict[str, Any], principal: Principal, *, key: str) -> None:
    payload = {**payload, "principal": ai.principal_data(principal)}
    outbox.enqueue(topic, payload, idempotency_key=key, max_attempts=ATTEMPTS)


# ── 근거 ─────────────────────────────────────────────────────────────────────────────────


def _head(paste: Paste) -> MailHead | None:
    return MailHead.objects.filter(paste=paste).first()


def _received(paste: Paste, head: MailHead | None) -> Received:
    """접수한 것. 대화에 머리줄이 있으면 읽기가 그것을 쓴다."""
    at = timezone.localtime(paste.pasted_at)
    sender = (head.sender_name or head.sender) if head else ""
    return Received(f"{at:%Y-%m-%d}", f"{at:%Y-%m-%d %H:%M}", sender)


def _sender_codes(head: MailHead | None) -> tuple[str, ...]:
    """같은 보낸 사람의 확인한 건이 간 거래처. 손으로 전달한 메일의 보낸 이는 고객이 아니다."""
    if head is None or head.manual:
        return ()
    codes = (
        Message.objects.filter(
            state=Message.State.CONFIRMED,
            decided_at__gte=now() - judge.SENDER_MEMORY,
            paste__mail__sender_hash=head.sender_hash,
        )
        .exclude(customer_code="")
        .values_list("customer_code", flat=True)
    )
    return tuple(codes)


def _sources() -> pipeline.Sources:
    customers, products = context.master()
    return pipeline.Sources(customers, products, services.draft_ledger())


# ── 반영 ─────────────────────────────────────────────────────────────────────────────────


def _locked(message_id: str) -> Message:
    return Message.objects.select_for_update().get(pk=message_id)


def _fail(message: Message, why: str) -> None:
    """읽지 못한 빈 건 — 손으로 채울 카드가 된다."""
    message.reading, message.reading_why = Message.Reading.FAILED, why[:200]
    message.save(update_fields=["reading", "reading_why"])


def _done(message: Message, why: str) -> None:
    message.reading, message.reading_why = Message.Reading.DONE, why[:200]
    message.save(update_fields=["reading", "reading_why"])


def _set_draft(message: Message, draft: drafting.Draft, extra: Mapping[str, Any]) -> None:
    message.draft = {**drafting.draft_to_dict(draft), **extra}
    message.text = draft.original


def _skipped(skip: frozenset[str]) -> str:
    words = [label for name, label in SKIPPED.items() if name in skip]
    return f"AI가 하지 않는 일: {'·'.join(words)}" if words else ""


# ── 건 읽기 ──────────────────────────────────────────────────────────────────────────────


def _asked_once(ref: str) -> str | None:
    """이미 답을 받은 건 읽기가 있으면 그때 붙인 거래처(따로 읽었으면 빈 글), 없으면 None.

    일감이 다시 도는 사이 지난 건이 바뀌어도 같은 호출의 답을 쓰게 한다.
    """
    if reading.answered(reading.CASE, ref):
        return ""
    run = (
        AiRun.objects.filter(
            purpose=reading.ONCE,
            input_ref__startswith=f"{ref}/",
            status__in=(AiRun.Status.OK, AiRun.Status.REFUSED),
        )
        .order_by("-created_at")
        .first()
    )
    return run.input_ref.partition("/")[2] if run else None


def read_cases(paste: Paste, principal: Principal) -> None:
    """묶음의 빈 건을 읽어 건마다 나눈다."""
    blank = paste.messages.filter(position=0).first()
    if blank is None or blank.reading != Message.Reading.CASE:
        return
    skip = frozenset(FlowSettings.current(paste.flow).ai_skip)
    head = _head(paste)
    received, sources, codes = _received(paste, head), _sources(), _sender_codes(head)
    ref = f"message:{blank.pk}"
    once = _asked_once(ref)
    if once is None:
        # 직원이 전달한 메일, 거래처나 품목을 AI 가 하지 않으면 맥락을 붙일 까닭이 없다.
        twice = (head and head.manual) or "customer" in skip or {"item", "qty"} <= skip
        once = "" if twice else pipeline.known_at_intake(paste.text, sources.customers, codes)
    trail = reading.Trail(f"{ref}/{once}" if once else ref, paste, blank, job=True)
    answer, first = pipeline.read_first(
        principal,
        paste.text,
        received=received,
        sources=sources,
        once=once,
        trail=trail,
    )
    with transaction.atomic():
        message = _locked(blank.pk)
        if message.reading != Message.Reading.CASE:
            return  # 읽는 사이 손으로 채우기
        if answer.answer is None:
            _fail(message, answer.failure)
            if answer.failure == reading.LIMITED and answer.run is not None:
                ai.limited(paste, message, answer.run, [], reading=True)
            ai.ready(paste, [message.pk])
            return
        assert answer.run is not None
        extra = {k: message.draft[k] for k in _EXTRA if k in message.draft}
        done: list[str] = []
        for i, case in enumerate(answer.answer["cases"]):
            row = message if i == 0 else Message(paste=paste, position=i)
            known = pipeline.known_for(case, sources, codes, skip)
            code = pipeline.code_of(paste.text, case, known, received)
            basis, items, state = None, None, Message.Reading.DONE
            if first and code == once:
                basis, items = first, case  # 한 번에 읽은 답이 그 건·거래처의 품목 답이다
            elif pipeline.wants_items(case, skip):
                state = Message.Reading.ITEMS
            draft = pipeline.draft_of(paste.text, case, items, known, basis, received)
            _set_draft(row, draft, extra)
            row.reading, row.reading_why = state, _skipped(skip)
            row.read_from = {"run": answer.run.pk, "index": i}
            flows.save_draft(row)
            if state == Message.Reading.ITEMS:
                _enqueue(TOPIC_ITEMS, {"message": row.pk}, principal, key=row.pk)
            else:
                done.append(row.pk)
        ai.ready(paste, done)


# ── 품목 읽기 ────────────────────────────────────────────────────────────────────────────


def _case_of(message: Message) -> Mapping[str, Any]:
    """그 건을 낸 건 읽기의 답(AI 실행에 남아 있다)."""
    at = message.read_from or {}
    run = AiRun.objects.get(pk=at["run"])
    assert isinstance(run.output, dict)
    case: Mapping[str, Any] = run.output["json"]["cases"][at["index"]]
    return case


def read_items(message: Message, principal: Principal) -> None:
    """건 하나의 품목을 읽는다."""
    if message.reading != Message.Reading.ITEMS:
        return
    paste = message.paste
    skip = frozenset(FlowSettings.current(paste.flow).ai_skip)
    head = _head(paste)
    received, sources, codes = _received(paste, head), _sources(), _sender_codes(head)
    case = _case_of(message)
    known = pipeline.known_for(case, sources, codes, skip)
    code = pipeline.code_of(paste.text, case, known, received)
    trail = reading.Trail(f"message:{message.pk}/{code}", paste, message, job=True)
    answer, basis = pipeline.read_lines(
        principal,
        paste.text,
        case,
        code,
        sources=sources,
        trail=trail,
    )
    with transaction.atomic():
        row = _locked(message.pk)
        if row.reading != Message.Reading.ITEMS:
            return
        if answer.answer is None:
            _done(row, f"{NO_ITEMS} {answer.failure}")  # 거래처·배송일·비고는 남는다
            if answer.failure == reading.LIMITED and answer.run is not None:
                ai.limited(paste, row, answer.run, [], reading=True)
        else:
            extra = {k: row.draft[k] for k in _EXTRA if k in row.draft}
            draft = pipeline.draft_of(paste.text, case, answer.answer, known, basis, received)
            _set_draft(row, draft, extra)
            row.reading = Message.Reading.DONE
            flows.save_draft(row)
        ai.ready(paste, [row.pk])


# ── 처리기 ───────────────────────────────────────────────────────────────────────────────


class CaseHandler:
    """Outbox `orders.read.case` 처리기."""

    def send(self, row: Outbox) -> None:
        paste = Paste.objects.filter(pk=row.payload["paste"]).first()
        if paste is not None:
            read_cases(paste, ai.principal_from(row.payload["principal"]))

    def lookup(self, row: Outbox) -> outbox.Seen:
        return outbox.Seen.NOT_FOUND

    def failed(self, row: Outbox, error: str) -> None:
        paste = Paste.objects.filter(pk=row.payload["paste"]).first()
        if paste is None:
            return
        with transaction.atomic():
            message = paste.messages.select_for_update().filter(position=0).first()
            if message is not None and message.reading == Message.Reading.CASE:
                _fail(message, JOB_FAILED)
                ai.ready(paste, [message.pk])


class ItemsHandler:
    """Outbox `orders.read.items` 처리기."""

    def send(self, row: Outbox) -> None:
        message = Message.objects.select_related("paste").filter(pk=row.payload["message"]).first()
        if message is not None:
            read_items(message, ai.principal_from(row.payload["principal"]))

    def lookup(self, row: Outbox) -> outbox.Seen:
        return outbox.Seen.NOT_FOUND

    def failed(self, row: Outbox, error: str) -> None:
        with transaction.atomic():
            message = Message.objects.select_for_update().filter(pk=row.payload["message"]).first()
            if message is not None and message.reading == Message.Reading.ITEMS:
                _done(message, f"{NO_ITEMS} {JOB_FAILED}")
                ai.ready(message.paste, [message.pk])
