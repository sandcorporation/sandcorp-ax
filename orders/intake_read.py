"""접수한 주문 글을 워커 일감으로 읽는다: 건 읽기(묶음마다) → 품목 읽기(건마다).

접수는 원문 전체를 담은 빈 건 하나만 남긴다. 건 읽기가 끝나면 한 트랜잭션에서 그 빈 건을 첫
건으로 채우고 나머지 건과 건별 품목 일감을 만든다. 답은 건이 아직 읽는 중일 때만 반영한다 — 손으로
채우기를 누른 건에 늦게 온 답은 버린다. 일감이 다시 돌아도 끝난 호출은 다시 부르지 않는다
(`Trail.job`).

사람이 거래처를 고른 건은 품목 읽기를 다시 건다(`queue_again`). 일감마다 새 `pick` 을 건에 적어,
적힌 것과 다른 일감의 답은 버린다. 같은 거래처의 끝난 답은 다시 쓴다.

일감 payload 에는 묶음·건 id 와 고른 거래처 코드만 싣는다 — 글은 싣지 않는다.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from django.db import transaction
from django.utils import timezone
from sandcorp_kit.ai.models import AiRun
from sandcorp_kit.core import outbox
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.ids import new_ulid
from sandcorp_kit.core.models import Outbox
from sandcorp_kit.core.principal import Principal

from intake import ai, flows
from intake.card_hooks import card_changed
from intake.models import FlowSettings, MailHead, Message, Paste
from orders import context, judge, pipeline, reading, reread, services
from orders import draft as drafting
from orders.check import Received, lines_of

TOPIC_CASE = "orders.read.case"
TOPIC_ITEMS = "orders.read.items"
ATTEMPTS = 3

OFF = "AI가 꺼져 있습니다."
JOB_FAILED = "읽는 일감이 실패했습니다."
NO_ITEMS = "품목을 읽지 못했습니다."
NOT_AGAIN = "품목을 다시 읽지 못했습니다."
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
    # 손으로 전달한 메일의 보낸 이는 전달한 직원이다 — 거래처 근거로 쓰지 않는다
    sender = (head.sender_name or head.sender) if head and not head.manual else ""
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


def read_items(
    message: Message, principal: Principal, *, picked: str = "", pick: str | None = None
) -> None:
    """건 하나의 품목을 읽는다. `picked` 는 사람이 고른 거래처 — 그때는 지금 초안의 줄에 합친다."""
    if not _awaits(message, pick):
        return
    paste = message.paste
    skip = frozenset(FlowSettings.current(paste.flow).ai_skip)
    head = _head(paste)
    received, sources, codes = _received(paste, head), _sources(), _sender_codes(head)
    case = _case_of(message)
    known = pipeline.known_for(case, sources, codes, skip)
    code = picked or pipeline.code_of(paste.text, case, known, received)
    if picked and _once_answer(message, picked):
        answer = reading.Reading(case)
        basis = pipeline.case_basis(paste.text, case, code, sources)
    else:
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
        if not _awaits(row, pick):
            return
        if answer.answer is None:
            why = NOT_AGAIN if picked else NO_ITEMS
            _done(row, f"{why} {answer.failure}")  # 거래처·배송일·비고·남은 줄은 그대로
            if answer.failure == reading.LIMITED and answer.run is not None:
                ai.limited(paste, row, answer.run, [], reading=True)
        else:
            extra = {k: row.draft[k] for k in (*_EXTRA, "picks") if k in row.draft}
            draft = pipeline.draft_of(
                paste.text, case, answer.answer, known, basis, received, code=code
            )
            if picked:
                current = drafting.draft_from_dict(row.draft)
                reread.merge(current, draft, lines_of(paste.text))
                draft = current
            _set_draft(row, draft, extra)
            row.reading = Message.Reading.DONE
            if picked:
                row.reading_why = _skipped(skip)
            flows.save_draft(row)
        ai.ready(paste, [row.pk])
        if picked:
            card_changed(row)


# ── 거래처를 골라 다시 읽기 ───────────────────────────────────────────────────────────────


def queue_again(message: Message, draft: drafting.Draft, principal: Principal) -> tuple[str, ...]:
    """확인 전 건의 거래처가 바뀌었다 — 읽은 건이면 품목 읽기를 새로 건다(부른 쪽 트랜잭션).

    돌려주는 것은 부른 쪽이 더 저장할 칸. 손으로 채운 건과 읽지 못한 건은 다시 읽지 않는다."""
    reading_now = (Message.Reading.DONE, Message.Reading.ITEMS)
    if not draft.customer.code or message.reading not in reading_now or not message.read_from:
        return ()
    settings = FlowSettings.current(message.paste.flow)
    if draft.kind == "other" or not pipeline.wants_items(
        _case_of(message), frozenset(settings.ai_skip)
    ):
        return ()
    # 일감 열쇠는 고를 때마다 새로 — 앞서 건 일감의 늦은 답은 이것이 달라 버린다
    pick = new_ulid()
    message.read_from = {**message.read_from, "pick": pick}
    if not settings.ai_enabled:
        message.reading, message.reading_why = Message.Reading.DONE, f"{NOT_AGAIN} {OFF}"
    else:
        message.reading, message.reading_why = Message.Reading.ITEMS, ""
        payload = {"message": message.pk, "code": draft.customer.code, "pick": pick}
        _enqueue(TOPIC_ITEMS, payload, principal, key=pick)
    return ("reading", "reading_why", "read_from")


def _awaits(message: Message, pick: str | None) -> bool:
    """이 일감의 답을 기다리는가. 그 사이 손으로 채웠거나 거래처가 또 바뀌었으면 아니다."""
    return (
        message.reading == Message.Reading.ITEMS and (message.read_from or {}).get("pick") == pick
    )


def _once_answer(message: Message, code: str) -> bool:
    """건 읽기가 `code` 거래처의 맥락으로 품목까지 한 번에 읽었는가 — 그러면 그 답을 다시 쓴다."""
    run = AiRun.objects.get(pk=(message.read_from or {})["run"])
    return run.purpose == reading.ONCE and run.input_ref.endswith(f"/{code}")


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
            read_items(
                message,
                ai.principal_from(row.payload["principal"]),
                picked=row.payload.get("code", ""),
                pick=row.payload.get("pick"),
            )

    def lookup(self, row: Outbox) -> outbox.Seen:
        return outbox.Seen.NOT_FOUND

    def failed(self, row: Outbox, error: str) -> None:
        with transaction.atomic():
            message = Message.objects.select_for_update().filter(pk=row.payload["message"]).first()
            if message is not None and _awaits(message, row.payload.get("pick")):
                why = NOT_AGAIN if "code" in row.payload else NO_ITEMS
                _done(message, f"{why} {JOB_FAILED}")
                ai.ready(message.paste, [message.pk])
