"""받은 메일·보낸 답장 보관 기한 — 지난 것의 본문·주소를 비운다(문맥 테넌트).

남기는 것: 건(`Paste`·`Message` 줄과 단계·시각), 원장(`LedgerEntry`) 줄의 action·시각·actor 와
칸 값이 아닌 키(`LEDGER_KEEP`), 받은 메일 머리의 보낸 이 해시·중복 키·시각, 답장 쓰기의 상태·시각·판
번호, 넘길 일(`Handoff`) 줄의 넘길 곳·까닭·시각·처리함. 그 건의 AI 실행(`AiRun`)은 입력·출력을
비우고, 넘길 일은 고객·본문을 비운다. 걸러낸 줄은 7일, 전달 확인 메일은 보관
기한이 지나면 줄째 지운다. 주기 작업은 `intake.jobs.mail_retention`.

새 거래처 제안은 끝 상태에 들어간 지 보관 기한이 지나면 전화·근거 문장·후보의 근거와 초안의
전화·주소를 비운다(이름·코드·상태는 남는다). 거래처 쓰기 일감에 실린 전화·주소는 일감이 끝난 지
보관 기한이 지나면 비운다. 열린 제안과 기한 안에 끝난 제안이 든 일감은 그대로다.

이번에 비운 건마다 지우기 트랜잭션이 끝난 뒤 `card_hooks.case_purged` 를 부른다 — Slack 카드를
지운 꼴로 고치는 일(kit Outbox 다시 그리기·재시도·dead)이 실패해도 지우기는 되돌아가지 않는다.
"""

from __future__ import annotations

import logging
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta

from django.db import transaction
from django.db.models import CharField, F, Func, Q, QuerySet, Value
from django.db.models.functions import Coalesce
from sandcorp_kit.ai.models import AiRun
from sandcorp_kit.core.clock import now

from connector.models import Job, ReplyMail, Write
from intake import card_hooks
from intake.mail_settings import KEEP_DAYS
from intake.models import Handoff, LedgerEntry, MailHead, Message, Paste
from mailgate.inbound import RECENT
from mailgate.models import FilteredMail, ForwardingConfirmation
from proposals.models import CustomerProposal
from proposals.services import SHEET as CUSTOMER_SHEET
from proposals.transitions import OPEN, TERMINAL

log = logging.getLogger(__name__)
KEEP = timedelta(days=KEEP_DAYS)
# 아직 보내는 중인 답장은 처리기가 받는 이·본문을 읽는다 — 끝난 뒤에 비운다.
IN_FLIGHT = (Write.Status.WAITING, Write.Status.SENDING)
# 초안에서 남기는 칸(본문·고객 칸이 아닌 것).
DRAFT_KEEP = ("at", "kind")
# 원장 줄에 칸 값(확인한 칸·AI 가 찾은 칸·다시 보낸 주소)이 들어가는 것과 거기서 남기는 키.
L = LedgerEntry.Action
LEDGER_SCRUB = (L.CONFIRMED, L.AI_SUGGESTED, L.REPLY_RESENT)
LEDGER_KEEP = frozenset(
    {"kind", "writes", "done", "via", "run", "status", "cost_usd", "asked", "edition", "read"}
)
# 새 거래처 초안·거래처 쓰기 일감에서 지우는 칸.
CONTACT = ("phone", "address")
FINISHED = (Job.Status.DONE, Job.Status.FAILED, Job.Status.MISMATCH, Job.Status.CLOSED)


@dataclass(frozen=True, slots=True)
class Purged:
    pastes: int
    heads: int
    replies: int
    filtered: int
    confirmations: int
    proposals: int

    def as_dict(self) -> dict[str, int]:
        return asdict(self)


def expired(paste: Paste) -> bool:
    """보관 기한이 지나 원문·주소를 비우는(비운) 메일 건."""
    return paste.source == Paste.Source.MAIL and paste.pasted_at < now() - KEEP


def purge() -> Purged:
    """보관 기한이 지난 것을 비운다. 다시 돌아도 같은 결과(이미 빈 줄은 건너뛴다)."""
    at = now()
    cutoff = at - KEEP
    with transaction.atomic():
        scrubbed, pastes = _pastes(cutoff)
        heads = (
            MailHead.objects.filter(received_at__lt=cutoff)
            .exclude(sender="", to=[], subject="", message_id="")
            .update(
                message_id="", sender="", sender_name="", to=[], subject="",
                in_reply_to="", references="",
            )
        )  # fmt: skip
        replies = (
            ReplyMail.objects.annotate(since=Coalesce("sent_at", "write__updated_at"))
            .filter(since__lt=cutoff)
            .exclude(write__status__in=IN_FLIGHT)
            .exclude(to="", subject="", text="", reason="")
            .update(to="", subject="", text="", reason="")
        )
        filtered, _ = FilteredMail.objects.filter(at__lt=at - RECENT).delete()
        confirmations, _ = ForwardingConfirmation.objects.filter(at__lt=cutoff).delete()
        proposals = _proposals(cutoff)
        _customer_jobs(cutoff)
    _purged(scrubbed)
    return Purged(pastes, heads, replies, filtered, confirmations, proposals)


def _purged(ids: list[str]) -> None:
    """비운 건마다 카드 갈고리 — 건 하나가 실패해도 나머지·지우기는 그대로 간다."""
    for message in Message.objects.filter(pk__in=ids).select_related("paste"):
        try:
            with transaction.atomic():
                card_hooks.case_purged(message)
        except Exception:
            log.exception("보관 기한 지난 건 %s 의 카드를 고치지 못했다", message.pk)


def _pastes(cutoff: datetime) -> tuple[list[str], int]:
    """메일로 받은 건의 원문과 건마다의 원문·초안 본문·AI 후보, 넘길 일의 고객·본문, 원장 칸 값,
    AI 실행 입력·출력. 이번에 비운 건 id 와 비운 원문 수."""
    old = Paste.objects.filter(source=Paste.Source.MAIL, pasted_at__lt=cutoff)
    messages = Message.objects.filter(paste__in=old).filter(
        ~Q(text="") | ~Q(ai={}) | Q(draft__has_key="text")
    )
    scrubbed: list[str] = []
    for m in messages.only("pk", "draft"):
        scrubbed.append(m.pk)
        draft = {k: m.draft[k] for k in DRAFT_KEEP if k in m.draft}
        Message.objects.filter(pk=m.pk).update(text="", draft=draft, ai={})
    Handoff.objects.filter(message__paste__in=old).exclude(customer="", text="").update(
        customer="", text=""
    )
    _ledger(old)
    ids = Message.objects.filter(paste__in=old).values_list("pk", flat=True)
    # 열쇠는 `message:<건>` 이고 읽기 호출은 뒤에 「/거래처」가 붙는다.
    runs = AiRun.objects.annotate(
        of=Func(
            F("input_ref"), Value("/"), Value(1), function="SPLIT_PART", output_field=CharField()
        )
    ).filter(of__in=[f"message:{pk}" for pk in ids])
    runs.exclude(input_text="", output__isnull=True).update(input_text="", output=None)
    return scrubbed, old.exclude(text="").update(text="")


def _ledger(old: QuerySet[Paste]) -> None:
    """원장 줄에서 칸 값을 지운다 — 줄·action·시각·actor 와 `LEDGER_KEEP` 키는 남는다."""
    entries = LedgerEntry.objects.filter(paste__in=old, action__in=LEDGER_SCRUB)
    for e in entries.only("pk", "data"):
        data = {k: v for k, v in (e.data or {}).items() if k in LEDGER_KEEP}
        if "handoffs" in (e.data or {}):  # 넘길 곳만, 까닭 글은 뺀다
            data["handoffs"] = [{"to": h.get("to", "")} for h in e.data["handoffs"]]
        if data != e.data:
            LedgerEntry.objects.filter(pk=e.pk).update(data=data)


def _proposals(cutoff: datetime) -> int:
    """끝난 새 거래처 제안의 전화·근거. 후보의 근거에는 전화번호가 들어간다. 비운 제안 수.

    끝 상태는 어떤 사건도 받지 않으므로 `updated_at` 이 끝난 때다.
    """
    held = ~Q(phone="") | ~Q(evidence=[]) | Q(draft__has_any_keys=list(CONTACT))
    old = CustomerProposal.objects.filter(held, state__in=TERMINAL, updated_at__lt=cutoff)
    count = 0
    for p in old.only("pk", "draft", "candidates"):
        count += CustomerProposal.objects.filter(pk=p.pk).update(
            phone="",
            evidence=[],
            candidates=[{**c, "reasons": []} for c in p.candidates],
            draft={k: v for k, v in p.draft.items() if k not in CONTACT},
        )
    return count


def _customer_jobs(cutoff: datetime) -> None:
    """끝난 거래처 쓰기 일감의 전화·주소 칸. 다시 보내기로 제안이 놓은 일감도 여기서 비운다."""
    in_use = CustomerProposal.objects.filter(
        Q(state__in=OPEN) | Q(updated_at__gte=cutoff), job__isnull=False
    ).values("job_id")
    old = (
        Job.objects.annotate(since=Coalesce("done_at", "created_at"))
        .filter(
            kind=Job.Kind.WRITE,
            status__in=FINISHED,
            payload__sheet=CUSTOMER_SHEET,
            since__lt=cutoff,
        )
        .exclude(pk__in=in_use)
    )
    for job in old.only("pk", "payload"):
        lines = [
            {**x, "cells": {k: v for k, v in x["cells"].items() if k not in CONTACT}}
            for x in job.payload["lines"]
        ]
        if lines != job.payload["lines"]:
            Job.objects.filter(pk=job.pk).update(payload={**job.payload, "lines": lines})
