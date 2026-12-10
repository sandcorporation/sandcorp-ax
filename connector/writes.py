"""확인한 주문을 엑셀에 쓰기: 일감 만들기, 결과 따라가기, 다시 보내기, 「엑셀에 직접 넣음」.

줄 id 는 확인 때 서버가 만든 `OrderLine.id` 다. 일감 하나가 주문의 줄들을 함께 쓴다.
「직접 넣음」은 직원 누구나 할 수 있고 원장에 남으며 되돌릴 수 없다.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from django.contrib.auth.base_user import AbstractBaseUser
from django.db import transaction
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.errors import Conflict

from connector import jobs
from connector.models import Job, Sheet, Write
from orders.models import LedgerEntry, Message, OrderLine

W = Write.Status


class StillWriting(Conflict):
    """도우미가 쓰기 직전 확인을 지나 쓰는 중이다 — 결과를 기다린다."""

    code = "still_writing"


class NotOpen(Conflict):
    """이미 완료됐거나 직접 넣음으로 닫힌 주문."""

    code = "write_not_open"


def cells(line: OrderLine) -> dict[str, Any]:
    """엑셀 주문장부 한 줄의 칸들(서버 칸 이름 → 값). 도우미 설정이 칸 이름을 열에 잇는다."""
    qty = line.qty.normalize() if isinstance(line.qty, Decimal) else line.qty
    return {
        "id": line.id,
        "received_at": line.received_on.isoformat(),
        "at": line.at,
        "source": line.source,
        "by": line.by,
        "customer_code": line.customer_code,
        "customer_name": line.customer_name,
        "item_raw": line.item_raw,
        "code": line.code,
        "qty": str(qty),
        "unit": line.unit,
        "price": line.price,
        "delivery_date": line.delivery_on.isoformat() if line.delivery_on else "",
        "status": line.status,
        "check": line.asked,
        "note": line.note,
    }


def _job(line_ids: list[str]) -> Job:
    lines = OrderLine.objects.filter(pk__in=line_ids).order_by("id")
    payload = [{"id": x.id, "cells": cells(x)} for x in lines]
    return jobs.create(Job.Kind.WRITE, {"sheet": Sheet.ORDERS.value, "lines": payload})


def enqueue(message_id: str) -> Write | None:
    """확인 직후: 그 확인이 더하거나 고친 줄을 쓰는 일감 하나."""
    entry = (
        LedgerEntry.objects.filter(message_id=message_id, action=LedgerEntry.Action.CONFIRMED)
        .order_by("-at")
        .first()
    )
    line_ids = [*entry.data.get("added", []), *entry.data.get("changed", [])] if entry else []
    if not line_ids:
        return None
    return Write.objects.create(message_id=message_id, job=_job(line_ids), lines=line_ids)


def _ledger(write: Write, action: str, by: AbstractBaseUser | None, **data: Any) -> None:
    message = write.message
    LedgerEntry.objects.create(
        action=action,
        actor_id=by.pk if by else None,
        paste_id=message.paste_id,
        message=message,
        data={"lines": write.lines, "job": write.job_id, **data},
    )


ON_JOB = {
    Job.Status.DONE: (W.DONE, LedgerEntry.Action.EXCEL_DONE),
    Job.Status.FAILED: (W.FAILED, LedgerEntry.Action.EXCEL_FAILED),
    Job.Status.MISMATCH: (W.MISMATCH, LedgerEntry.Action.EXCEL_MISMATCH),
}


def follow(job: Job) -> None:
    """쓰기 일감이 끝났을 때 주문의 쓰기 상태를 따라 바꾸고 원장에 남긴다."""
    if job.status not in ON_JOB:
        return
    status, action = ON_JOB[Job.Status(job.status)]
    write = Write.objects.select_for_update().filter(job=job, status=W.WAITING).first()
    if write is None:
        return  # 이미 따라갔거나 직접 넣음으로 닫혔다
    write.status, write.updated_at = status, now()
    write.save(update_fields=["status", "updated_at"])
    _ledger(write, action, None, result=job.result)


def _open_write(message_id: str, allowed: tuple[str, ...]) -> Write:
    write = Write.objects.select_for_update().filter(message_id=message_id).first()
    if write is None or write.status not in allowed:
        raise NotOpen("다시 보내거나 닫을 수 있는 쓰기가 아니다")
    return write


@transaction.atomic
def resend(message_id: str, by: AbstractBaseUser) -> Write:
    write = _open_write(message_id, (W.FAILED, W.MISMATCH))
    write.job, write.status, write.updated_at = _job(write.lines), W.WAITING, now()
    write.save(update_fields=["job", "status", "updated_at"])
    _ledger(write, LedgerEntry.Action.EXCEL_RESENT, by)
    return write


@transaction.atomic
def manual(message_id: str, by: AbstractBaseUser) -> Write:
    """「엑셀에 직접 넣음」. 도우미가 쓰기 직전 확인 전이면 일감을 닫고, 쓰는 중이면 기다린다."""
    write = _open_write(message_id, (W.WAITING, W.FAILED, W.MISMATCH))
    if write.status == W.WAITING and not jobs.close(write.job_id):
        raise StillWriting("도우미가 쓰는 중입니다. 결과를 기다립니다.")
    write.status, write.updated_at = W.MANUAL, now()
    write.save(update_fields=["status", "updated_at"])
    _ledger(write, LedgerEntry.Action.EXCEL_MANUAL, by)
    return write


def status_of(message: Message) -> Write | None:
    return Write.objects.filter(message=message).first()
