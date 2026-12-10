"""일감 끌어오기·집기·결과 보고(kit 전이표 + 임대).

집기는 조건부 UPDATE 라 두 도우미가 같은 일감을 함께 집지 못한다. 집은 기한(2분)이 지난 일감은
다시 집힐 수 있고, 그때 `attempts` 가 올라 옛 주인의 결과 보고는 거절된다. 결과 보고는 멱등이다
— 같은 주인이 같은 결과를 두 번 보내도 한 번 끝난 것으로 본다.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from django.db.models import F, Q
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.errors import Conflict, NotFound
from sandcorp_kit.core.lease import held
from sandcorp_kit.core.transitions import (
    DONE,
    FAILED,
    LEASED,
    NOW,
    OPEN,
    Edge,
    StateMachine,
)

from connector.models import Job

LEASE = timedelta(minutes=2)
BATCH = 20
S = Job.Status

MACHINE = StateMachine(
    Job,
    kinds={S.OPEN: OPEN, S.LEASED: LEASED, S.DONE: DONE, S.FAILED: FAILED},
    initial=[S.OPEN],
    edges={
        "claim": Edge([S.OPEN], S.LEASED),
        "retake": Edge([S.LEASED], S.LEASED, where=Q(locked_until__lt=NOW)),
        "finish": Edge([S.LEASED], S.DONE),
        "fail": Edge([S.LEASED], S.FAILED),
    },
)


class NotOwner(Conflict):
    """집은 기한이 지났거나 다른 도우미가 다시 집은 일감."""

    code = "not_owner"


def create(kind: str, payload: dict[str, Any] | None = None) -> Job:
    job = Job(kind=kind, payload=payload or {})
    MACHINE.check_initial(Job.Status.OPEN, job)
    job.save(force_insert=True)
    return job


def claim() -> list[Job]:
    """문맥 테넌트의 대기 일감(과 기한 지난 집힌 일감)을 집는다."""
    until = now() + LEASE
    taken: list[str] = []
    candidates = Job.objects.filter(
        Q(status=S.OPEN) | Q(status=S.LEASED, locked_until__lt=now())
    ).values_list("pk", "status")[:BATCH]
    for pk, status in candidates:
        edge = "claim" if status == S.OPEN else "retake"
        if MACHINE.transition(
            Job.objects, pk, edge, locked_until=until, attempts=F("attempts") + 1
        ):
            taken.append(pk)
    return list(Job.objects.filter(pk__in=taken))


def report(job_id: str, attempt: int, ok: bool, result: dict[str, Any]) -> Job:
    """결과 보고. `attempt` 는 집을 때 받은 표지 — 기한이 지나 남이 다시 집었으면 거절."""
    job = Job.objects.filter(pk=job_id).first()
    if job is None:
        raise NotFound("일감이 없다")
    target = S.DONE if ok else S.FAILED
    if job.status == target and job.attempts == attempt and job.result == result:
        return job  # 같은 보고를 다시 보냈다
    mark = Q(attempts=attempt)
    changed = MACHINE.transition(
        Job.objects,
        job_id,
        "finish" if ok else "fail",
        guard=held(mark),
        result=result,
        done_at=now(),
    )
    if not changed:
        raise NotOwner("집은 기한이 지났거나 이미 끝난 일감이다")
    job.refresh_from_db()
    return job
