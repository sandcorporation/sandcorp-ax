"""새 거래처 제안의 보관 기한 — `intake.retention.purge` 의 트랜잭션에서 돈다(문맥 테넌트).

제안은 끝 상태에 들어간 지 보관 기한이 지나면 전화·근거 문장·후보의 근거와 초안의 전화·주소를
비운다(이름·코드·상태는 남는다). 거래처 쓰기 일감에 실린 전화·주소는 일감이 끝난 지 보관 기한이
지나면 비운다. 열린 제안과 기한 안에 끝난 제안이 든 일감은 그대로다.
"""

from __future__ import annotations

from datetime import datetime

from django.db.models import Q
from django.db.models.functions import Coalesce

from connector.models import Job
from proposals.models import CustomerProposal
from proposals.services import SHEET as CUSTOMER_SHEET
from proposals.transitions import OPEN, TERMINAL

# 새 거래처 초안·거래처 쓰기 일감에서 지우는 칸.
CONTACT = ("phone", "address")
FINISHED = (Job.Status.DONE, Job.Status.FAILED, Job.Status.MISMATCH, Job.Status.CLOSED)


def purge(cutoff: datetime) -> int:
    """`cutoff` 앞에 끝난 제안과 거래처 쓰기 일감의 전화·주소를 비운다. 비운 제안 수."""
    count = _proposals(cutoff)
    _customer_jobs(cutoff)
    return count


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
