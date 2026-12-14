"""일감 끌어오기·집기·결과 보고(kit 전이표 + 임대).

집기는 조건부 UPDATE 라 두 도우미가 같은 일감을 함께 집지 못한다. 집은 기한(2분)이 지난 일감은
다시 집힐 수 있고, 그때 `attempts` 가 올라 옛 주인의 결과 보고는 거절된다. 결과 보고는 멱등이다
— 같은 주인이 같은 결과를 두 번 보내도 한 번 끝난 것으로 본다.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from django.db import transaction
from django.db.models import F, Q
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.errors import Conflict, InvalidArgs, NotFound
from sandcorp_kit.core.lease import held
from sandcorp_kit.core.transitions import (
    DONE,
    FAILED,
    LEASED,
    NEEDS_HUMAN,
    NOW,
    OPEN,
    Edge,
    StateMachine,
)
from sandcorp_kit.jobs.registry import JobContext, periodic

from connector import mapping
from connector.common_model import KINDS
from connector.models import Job, LedgerFile, Snapshot

LEASE = timedelta(minutes=2)
BATCH = 20
# 새 줄을 더하지 않는 장부 시트: 공용 모형 가운데 새 줄은 주문장부와 거래처만이다.
NO_NEW_ROWS = frozenset(KINDS) - {"orders", "customers"}
S = Job.Status

MACHINE = StateMachine(
    Job,
    kinds={
        S.OPEN: OPEN,
        S.LEASED: LEASED,
        S.WRITING: LEASED,
        S.DONE: DONE,
        S.FAILED: FAILED,
        S.MISMATCH: NEEDS_HUMAN,
        S.CLOSED: DONE,
    },
    initial=[S.OPEN],
    edges={
        "claim": Edge([S.OPEN], S.LEASED),
        "retake": Edge([S.LEASED, S.WRITING], S.LEASED, where=Q(locked_until__lt=NOW)),
        # 쓰기 직전 확인: 아직 기한 안이고 닫히지 않았을 때만 쓴다
        "begin": Edge([S.LEASED], S.WRITING, where=Q(locked_until__gte=NOW)),
        "release": Edge([S.LEASED, S.WRITING], S.OPEN),  # 엑셀 사용 중·읽기 전용 — 다시 대기
        "finish": Edge([S.LEASED, S.WRITING], S.DONE),
        "fail": Edge([S.LEASED, S.WRITING], S.FAILED),
        "mismatch": Edge([S.WRITING], S.MISMATCH),
        "close": Edge([S.OPEN, S.LEASED], S.CLOSED),  # 「엑셀에 직접 넣음」— 쓰기 직전 확인 전만
    },
)
OUTCOMES = {
    "done": ("finish", S.DONE),
    "failed": ("fail", S.FAILED),
    "mismatch": ("mismatch", S.MISMATCH),
    "wait": ("release", S.OPEN),
}


class NotOwner(Conflict):
    """집은 기한이 지났거나 다른 도우미가 다시 집은 일감."""

    code = "not_owner"


def _adds_rows(payload: dict[str, Any]) -> bool:
    if payload.get("update_only"):
        return False
    return any(not line.get("update_only") for line in payload.get("lines", []))


def create(kind: str, payload: dict[str, Any] | None = None) -> Job:
    """새 대기 일감. 쓰기 일감은 지금 맞춤(`map`)을 싣는다 — 그 뒤 맞춤이 바뀌어도 도우미는
    만들 때의 것으로 쓴다. 확인된 맞춤이 없는 시트면 싣지 않는다(도우미 설정 파일 값).

    `NO_NEW_ROWS` 시트에 새 줄이 생길 수 있는 쓰기(`update_only` 가 아닌 줄)는 `InvalidArgs`."""
    payload = dict(payload or {})
    if kind == Job.Kind.WRITE and payload.get("sheet") in NO_NEW_ROWS and _adds_rows(payload):
        raise InvalidArgs(f"{KINDS[payload['sheet']]} 시트에는 새 줄을 쓰지 않는다")
    if kind == Job.Kind.WRITE and (found := mapping.helper_sheets().get(payload.get("sheet", ""))):
        payload["map"] = found
    job = Job(kind=kind, payload=payload)
    MACHINE.check_initial(Job.Status.OPEN, job)
    job.save(force_insert=True)
    return job


def _file_only() -> set[str]:
    """장부 파일로 시작해 도우미 사본이 한 번도 없던 공용 모형 시트."""
    if not LedgerFile.objects.exists():
        return set()
    copied = Snapshot.objects.filter(source=Snapshot.Source.HELPER)
    return set(KINDS) - set(copied.values_list("sheet", flat=True))


def _with_map(jobs: list[Job], usable: dict[str, mapping.MappedSheet]) -> None:
    """파일로만 시작한 시트의 쓰기 일감에 지금 맞춤을 싣는다."""
    for job in jobs:
        sheet = job.payload.get("sheet")
        if sheet in usable and job.payload.get("map") != usable[sheet]:
            job.payload = {**job.payload, "map": usable[sheet]}
            job.save(update_fields=["payload"])


@transaction.atomic
def restamp() -> None:
    """맞춤을 확인할 때: 파일로만 시작한 시트의 아직 집지 않은 쓰기 일감 전부에 새 맞춤을 싣는다.

    내줄 때 고르면 늦다 — 도우미가 첫 묶음을 쓰고 사본을 보내면 그 시트는 「파일로만」이 아니게 되어
    남은 일감의 맞춤이 옛것인지 알 수 없다."""
    file_only = _file_only()
    usable = {k: v for k, v in mapping.helper_sheets().items() if k in file_only}
    waiting = Job.objects.select_for_update().filter(
        kind=Job.Kind.WRITE, status=S.OPEN, payload__sheet__in=list(usable)
    )
    _with_map(list(waiting), usable)


def held_sheets() -> set[str]:
    """쓸 맞춤이 없어 `claim` 이 내주지 않는 채 쓰기 일감이 기다리는 시트."""
    held = _file_only() - set(mapping.helper_sheets())
    waiting = Job.objects.filter(kind=Job.Kind.WRITE, status=S.OPEN, payload__sheet__in=held)
    return set(waiting.values_list("payload__sheet", flat=True))


def claim() -> list[Job]:
    """문맥 테넌트의 대기 일감(과 기한 지난 집힌 일감)을 집는다.

    파일로만 시작한 시트에 도우미가 쓸 맞춤이 없으면 그 시트의 쓰기 일감은 내주지 않는다. 그런
    시트의 일감은 만들 때 맞춤이 없었거나 옛것일 수 있어 내줄 때 지금 맞춤을 싣는다."""
    until = now() + LEASE
    taken: list[str] = []
    file_only = _file_only()
    usable = mapping.helper_sheets() if file_only else {}
    candidates = Job.objects.filter(
        Q(status=S.OPEN) | Q(status__in=(S.LEASED, S.WRITING), locked_until__lt=now())
    )
    if held_back := file_only - set(usable):
        candidates = candidates.exclude(kind=Job.Kind.WRITE, payload__sheet__in=held_back)
    for pk, status in candidates.values_list("pk", "status")[:BATCH]:
        edge = "claim" if status == S.OPEN else "retake"
        if MACHINE.transition(
            Job.objects, pk, edge, locked_until=until, attempts=F("attempts") + 1
        ):
            taken.append(pk)
            if status == S.WRITING:  # 쓰는 중 기한이 지났다 — 결과 모름, 다음은 id 로 대조부터
                job = Job.objects.get(pk=pk)
                job.payload = {**job.payload, "resume": True}
                job.save(update_fields=["payload"])
    found = list(Job.objects.filter(pk__in=taken))
    if file_only:  # 집는 사이 맞춤을 다시 확인했을 수 있어 맞춤을 새로 읽는다
        usable = {k: v for k, v in mapping.helper_sheets().items() if k in file_only}
        _with_map([j for j in found if j.kind == Job.Kind.WRITE], usable)
    return found


def _get(job_id: str) -> Job:
    job = Job.objects.filter(pk=job_id).first()
    if job is None:
        raise NotFound("일감이 없다")
    return job


def begin(job_id: str, attempt: int) -> Job:
    """쓰기 직전 확인. 닫혔거나 기한이 지난 일감이면 `NotOwner` — 도우미는 쓰지 않는다."""
    job = _get(job_id)
    if job.status == S.WRITING and job.attempts == attempt:
        return job
    if not MACHINE.transition(Job.objects, job_id, "begin", guard=held(Q(attempts=attempt))):
        raise NotOwner("닫혔거나 집은 기한이 지난 일감이다")
    job.refresh_from_db()
    return job


def report(job_id: str, attempt: int, outcome: str, result: dict[str, Any]) -> Job:
    """결과 보고. `attempt` 는 집을 때 받은 표지 — 기한이 지나 남이 다시 집었으면 거절."""
    if outcome not in OUTCOMES:
        raise InvalidArgs(f"결과는 {', '.join(OUTCOMES)} 중 하나다")
    job = _get(job_id)
    edge, target = OUTCOMES[outcome]
    if job.status == target and job.attempts == attempt and job.result == result:
        return job  # 같은 보고를 다시 보냈다
    fields: dict[str, Any] = {"result": result}
    if target != S.OPEN:
        fields["done_at"] = now()
    elif job.status == S.WRITING:
        # 쓰다 막혔다 — 일부 줄은 이미 들어갔을 수 있어 다음은 줄 id 로 대조부터
        fields["payload"] = {**job.payload, "resume": True}
    if not MACHINE.transition(Job.objects, job_id, edge, guard=held(Q(attempts=attempt)), **fields):
        raise NotOwner("집은 기한이 지났거나 이미 끝난 일감이다")
    job.refresh_from_db()
    return job


def close(job_id: str, by_hand: bool = False) -> bool:
    """아직 쓰기 직전 확인 전인 일감을 닫는다. 쓰는 중이거나 이미 끝났으면 False.
    `by_hand` 면 사람이 그 값을 엑셀에 넣었다고 표시한다."""
    fields: dict[str, Any] = {"done_at": now()}
    if by_hand:
        fields["result"] = {"manual": True}
    return bool(MACHINE.transition(Job.objects, job_id, "close", **fields))


@periodic("connector.look_unknown", cron="*/10 * * * *", scope="global", missed="skip", retries=1)
def look_unknown(run: JobContext) -> dict[str, int]:
    """알 수 없는 답장을 10분마다 서비스에 묻는다(`connector.replies.look_unknown`, 빌 때까지)."""
    from connector import replies  # replies 가 intake·mailgate 를 끌어온다 — 작업 등록만 먼저

    looked = 0
    while n := replies.look_unknown():  # 물은 답장은 `looked_at` 이 지금이라 다음 묶음에서 빠진다
        looked += n
    return {"looked": looked}
