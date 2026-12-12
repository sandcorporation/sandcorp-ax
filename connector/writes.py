"""확인한 건을 엑셀에 쓰기: 일감 만들기, 결과 따라가기, 다시 보내기, 「엑셀에 직접 넣음」.

쓸 줄(id·칸)과 시트는 건의 흐름이 정한다(`Flow.write_rows`). 일감 하나가 건 하나의 줄들을 함께
쓴다. 「직접 넣음」은 직원 누구나 할 수 있고 원장에 남으며 되돌릴 수 없다.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from django.contrib.auth.base_user import AbstractBaseUser
from django.db import transaction
from django.db.models import Q
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.errors import Conflict

from connector import jobs, replies, snapshots
from connector.common_model import KINDS
from connector.models import Helper, Job, Snapshot, Write
from intake import flows
from intake.card_hooks import card_changed
from intake.config_flow import ConfigFlow
from intake.models import LedgerEntry, Message

W = Write.Status
OPEN = (W.WAITING, W.FAILED, W.MISMATCH)  # 엑셀에 아직 안 들어간 쓰기 — 손쓸 때까지 확인할 건에


class StillWriting(Conflict):
    """도우미가 쓰기 직전 확인을 지나 쓰는 중이다 — 결과를 기다린다."""

    code = "still_writing"


class NotOpen(Conflict):
    """이미 완료됐거나 직접 넣음으로 닫힌 건."""

    code = "write_not_open"


class Duplicated(Conflict):
    """엑셀 사본에 같은 id 두 줄 — 한 줄을 지우기 전엔 그 id 로 쓰지 않는다."""

    code = "write_duplicated"


def _duplicated(flow: flows.Flow, ids: list[str]) -> list[str]:
    return [i for i in ids if not snapshots.writable(flow.write_sheet, i)]


def _job(flow: flows.Flow, ids: list[str]) -> Job:
    payload = {"sheet": flow.write_sheet, "lines": flow.write_rows(ids)}
    return jobs.create(Job.Kind.WRITE, payload)


def enqueue(message_id: str) -> Write | None:
    """확인 직후: 그 확인이 쓰라고 한 줄들(원장 확인 줄의 `writes`)을 쓰는 일감 하나."""
    entry = (
        LedgerEntry.objects.filter(message_id=message_id, action=LedgerEntry.Action.CONFIRMED)
        .select_related("message__paste")
        .order_by("-at")
        .first()
    )
    ids = list(entry.data.get("writes", [])) if entry else []
    if entry is None or entry.message is None or not ids:
        return None
    flow = flows.of(entry.message)
    if isinstance(flow, ConfigFlow) and flow.replies:
        return replies.enqueue(entry.message, flow)
    if not flow.write_sheet:
        return None
    job, duplicated = _job(flow, ids), _duplicated(flow, ids)
    if not duplicated:
        return Write.objects.create(message_id=message_id, job=job, lines=ids)
    jobs.close(job.pk)  # 도우미가 집지 않는다 — 건은 불일치로 멈춘다
    write = Write.objects.create(message_id=message_id, job=job, lines=ids, status=W.MISMATCH)
    _ledger(write, LedgerEntry.Action.WRITE_MISMATCH, None, duplicate=duplicated)
    return write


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
    Job.Status.DONE: (W.DONE, LedgerEntry.Action.WRITE_DONE),
    Job.Status.FAILED: (W.FAILED, LedgerEntry.Action.WRITE_FAILED),
    Job.Status.MISMATCH: (W.MISMATCH, LedgerEntry.Action.WRITE_MISMATCH),
}


# 건(`Write`)이 아닌 것이 일감을 든 쪽(새 거래처 제안)이 걸어 두는 함수.
FOLLOWERS: list[Callable[[Job], None]] = []


def on_job_end(hook: Callable[[Job], None]) -> None:
    FOLLOWERS.append(hook)


def follow(job: Job) -> None:
    """쓰기 일감이 끝났을 때: 일감을 든 쪽에 알리고, 건의 쓰기면 상태를 따라 바꾸고 원장에 남긴다.
    부른 쪽(`do_result`) 트랜잭션에서 돈다."""
    if job.status not in ON_JOB:
        return
    for hook in FOLLOWERS:
        hook(job)
    status, action = ON_JOB[Job.Status(job.status)]
    write = Write.objects.select_for_update().filter(job=job, status=W.WAITING).first()
    if write is None:
        return  # 이미 따라갔거나 직접 넣음으로 닫혔다
    write.status, write.updated_at = status, now()
    write.save(update_fields=["status", "updated_at"])
    _ledger(write, action, None, result=job.result)
    card_changed(write.message)


def _open_write(message_id: str, allowed: tuple[str, ...]) -> Write:
    write = (
        Write.objects.select_for_update()
        .select_related("message__paste")
        .filter(message_id=message_id, target=Write.Target.EXCEL)
        .first()
    )
    if write is None or write.status not in allowed:
        raise NotOpen("다시 보내거나 닫을 수 있는 쓰기가 아니다")
    return write


@transaction.atomic
def resend(message_id: str, by: AbstractBaseUser) -> Write:
    write = _open_write(message_id, (W.FAILED, W.MISMATCH))
    flow = flows.of(write.message)
    if duplicated := _duplicated(flow, write.lines):
        listed = ", ".join(duplicated)
        raise Duplicated(f"엑셀에 같은 id 두 줄({listed}) — 한 줄을 지운 뒤 다시 보내세요.")
    write.job, write.status, write.updated_at = _job(flow, write.lines), W.WAITING, now()
    write.save(update_fields=["job", "status", "updated_at"])
    _ledger(write, LedgerEntry.Action.WRITE_RESENT, by)
    card_changed(write.message)
    return write


@transaction.atomic
def manual(message_id: str, by: AbstractBaseUser) -> Write:
    """「엑셀에 직접 넣음」. 도우미가 쓰기 직전 확인 전이면 일감을 닫고, 쓰는 중이면 기다린다."""
    write = _open_write(message_id, OPEN)
    if write.status == W.WAITING and write.job_id and not jobs.close(write.job_id):
        raise StillWriting("도우미가 쓰는 중입니다. 결과를 기다립니다.")
    write.status, write.updated_at = W.MANUAL, now()
    write.save(update_fields=["status", "updated_at"])
    # 도우미 사본이 오지 않는 시트의 줄은 사본에 보일 때까지 장부에 남는다(`helped_manual_lines`).
    # 도우미를 깔았는지로 가르지 않는다 — 다시 확인하기 전·시험 설치는 사본을 보내지 않는다.
    sheet = write.job.payload.get("sheet") if write.job else None
    copied = Snapshot.objects.filter(sheet=sheet, source=Snapshot.Source.HELPER)
    mark = {} if copied.exists() else {"unhelped": True}
    _ledger(write, LedgerEntry.Action.WRITE_MANUAL, by, **mark)
    card_changed(write.message)
    return write


def waiting(flow_key: str) -> list[Write]:
    """그 업무의 손으로 닫을 수 있는 대기 쓰기 — 도우미가 쓰는 중인 것은 뺀다."""
    found = Write.objects.filter(
        status=W.WAITING, target=Write.Target.EXCEL, message__paste__flow=flow_key
    )
    return list(found.exclude(job__status=Job.Status.WRITING).order_by("updated_at", "pk"))


@dataclass(frozen=True)
class Closed:
    closed: int
    busy: int  # 도우미가 쓰는 중이라 남은 수


def close_by_hand(
    message_ids: Iterable[str], job_ids: Iterable[str], by: AbstractBaseUser
) -> Closed:
    """여럿을 한 번에 「직접 넣음」. `job_ids` 는 건이 없는 일감(단가 등). 그 사이 끝났거나
    닫힌 것은 건너뛰고, 도우미가 쓰는 중인 것은 남긴다."""
    closed = busy = 0
    for message_id in message_ids:
        try:
            manual(message_id, by)
        except StillWriting:
            busy += 1
        except NotOpen:
            continue
        else:
            closed += 1
    for job_id in job_ids:
        with transaction.atomic():
            if jobs.close(job_id, by_hand=True):
                closed += 1
                job = Job.objects.get(pk=job_id)
                LedgerEntry.objects.create(
                    action=LedgerEntry.Action.WRITE_MANUAL,
                    actor_id=by.pk,
                    data={"lines": [x["id"] for x in job.payload.get("lines", [])], "job": job_id},
                )
            elif Job.objects.filter(pk=job_id, status=Job.Status.WRITING).exists():
                busy += 1
    return Closed(closed, busy)


def manual_lines() -> set[str]:
    """「직접 넣음」으로 닫힌 쓰기의 줄 id — 사람이 엑셀에 손으로 넣었으니 미기록 줄이 아니다."""
    out: set[str] = set()
    for lines in Write.objects.filter(status=W.MANUAL).values_list("lines", flat=True):
        out.update(str(x) for x in lines)
    return out


def helped_manual_lines() -> set[str]:
    """「직접 넣음」 줄 가운데 앱 장부에서 빼는 것 — 도우미 사본이 오는 시트에서 닫아 곧 따라온다.
    그렇지 않은 줄은 그 id 가 사본에 보이기 전까지 앱 장부가 그 주문이다."""
    unhelped = LedgerEntry.objects.filter(
        action=LedgerEntry.Action.WRITE_MANUAL, data__unhelped=True
    )
    kept = {str(x) for data in unhelped.values_list("data", flat=True) for x in data["lines"]}
    return manual_lines() - kept


def hand_priced(sheet: str) -> set[str]:
    """그 시트의 마지막 사본보다 늦게 사람이 손으로 단가를 넣은 줄 id."""
    closed = Job.objects.filter(kind=Job.Kind.WRITE, status=Job.Status.CLOSED, result__manual=True)
    closed = closed.filter(payload__sheet=sheet)
    if snapshot := Snapshot.objects.filter(sheet=sheet).first():
        closed = closed.filter(done_at__gt=snapshot.read_at)
    return {
        str(line["id"])
        for payload in closed.values_list("payload", flat=True)
        for line in payload.get("lines", [])
    }


_WAIT = {
    "Busy": "엑셀이 사용 중이라 끝나길 기다리는 중입니다.",
    "ReadOnly": "엑셀 파일이 읽기 전용으로 열려 있어 쓰지 못하고 기다리는 중입니다.",
}


def _unwritten_prices(write: Write, missing: set[str]) -> str:
    """못 쓴 줄에 실려 있던 단가 — 손으로 다시 넣을 때 빠뜨리지 않게 이유에 붙인다."""
    payload = write.job.payload if write.job and isinstance(write.job.payload, dict) else {}
    named: dict[str, Any] = payload.get("what") or {}
    found = []
    for line in payload.get("lines", []):
        cells = line.get("cells") or {}
        if line.get("id") in missing and cells.get("price") not in (None, ""):
            name = named.get(line["id"]) or " ".join(
                str(x) for x in (cells.get("customer_name"), cells.get("item_raw")) if x
            )
            found.append(f"{name or '엑셀 줄'} {int(cells['price']):,}")
    return f" 못 쓴 단가: {', '.join(found)}." if found else ""


def reason(write: Write, held: set[str] | None = None) -> str:
    """쓰기 상태 줄·카드의 이유 한 줄."""
    result = write.job.result if write.job and isinstance(write.job.result, dict) else {}
    if write.status == W.FAILED:
        return str(result.get("error") or "도우미가 쓰지 못했습니다.")
    if write.status == W.WAITING:
        if waits := _WAIT.get(str(result.get("wait") or ""), ""):
            return waits
        sheet = write.job.payload.get("sheet") if write.job else None
        if sheet in (jobs.held_sheets() if held is None else held) and Helper.objects.exists():
            return f"「{KINDS[sheet]}」 탭 맞춤이 필요합니다"
        return ""
    if write.status == W.MISMATCH:
        if result.get("duplicate"):
            return "엑셀에 겹친 줄이 있어 쓰지 않았습니다."
        if result.get("missing"):
            return "엑셀에서 줄을 찾지 못해 쓰지 않았습니다." + _unwritten_prices(
                write, {str(x) for x in result["missing"]}
            )
        return "엑셀 줄이 확인한 값과 다릅니다."
    if write.status == W.MANUAL:
        return "엑셀에 직접 넣음 · 되돌릴 수 없음"
    return ""


def pending_lines(sheet: str) -> set[str]:
    """엑셀 사본에 아직 반영되지 않은 쓰기의 줄 id.

    대기·실패·불일치 쓰기의 줄, 그리고 완료·직접 넣음이어도 그 시트의 마지막 사본보다 늦게 끝난
    쓰기의 줄.
    """
    snapshot = Snapshot.objects.filter(sheet=sheet).first()
    done = Q(status__in=(W.DONE, W.MANUAL))
    if snapshot is not None:
        done &= Q(updated_at__gt=snapshot.read_at)
    out: set[str] = set()
    for lines in Write.objects.filter(Q(status__in=OPEN) | done).values_list("lines", flat=True):
        out.update(str(x) for x in lines)
    return out


def status_of(message: Message) -> Write | None:
    return Write.objects.filter(message=message).first()


def written(ids: Iterable[str]) -> set[str]:
    """이미 엑셀에 한 번 들어간 줄 id — 쓰기 완료나 「직접 넣음」 기록이 있는 줄."""
    ids = list(ids)
    if not ids:
        return set()
    has = Q()
    for i in ids:
        has |= Q(lines__contains=[i])
    out: set[str] = set()
    for lines in Write.objects.filter(has, status__in=(W.DONE, W.MANUAL)).values_list(
        "lines", flat=True
    ):
        out.update(str(x) for x in lines)
    return out & set(ids)
