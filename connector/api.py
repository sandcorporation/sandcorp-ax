"""도우미 끝점(`/helper/…`). 기계 자격(Bearer)만 쓰고 사람 세션은 못 쓴다."""

from __future__ import annotations

import gzip
import io
import json
from collections.abc import Callable
from functools import wraps
from typing import Any

from django.db import transaction
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.errors import InvalidArgs, NotPermitted
from sandcorp_kit.perm.check import current_principal, require

from connector import clients, headers, jobs, mapping, snapshots, writes
from connector.models import Helper, Job

type View = Callable[..., HttpResponse]


def helper_api(view: View, method: Callable[[View], View] = require_POST) -> View:
    @csrf_exempt
    @method
    @wraps(view)
    def guarded(request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        principal = current_principal(request)
        if principal.kind != "client":
            raise NotPermitted("도우미 자격만 쓴다")
        require(principal, clients.SCOPE)
        Helper.objects.update_or_create(
            defaults={
                "client_id": principal.client_id or "",
                "version": request.headers.get("X-Helper-Version", "")[:32],
                "seen_at": now(),
            }
        )
        return view(request, *args, **kwargs)

    return guarded


def _body(request: HttpRequest) -> dict[str, Any]:
    raw = request.body
    if len(raw) > snapshots.MAX_BYTES:
        raise InvalidArgs("본문이 너무 크다")
    if request.headers.get("Content-Encoding") == "gzip":
        with gzip.GzipFile(fileobj=io.BytesIO(raw)) as f:
            raw = f.read(snapshots.MAX_BYTES + 1)
        if len(raw) > snapshots.MAX_BYTES:
            raise InvalidArgs("본문이 너무 크다")
    try:
        data = json.loads(raw or b"{}")
    except ValueError as e:
        raise InvalidArgs("JSON 이 아니다") from e
    if not isinstance(data, dict):
        raise InvalidArgs("JSON 객체여야 한다")
    return data


def _job(job: Any) -> dict[str, Any]:
    return {"id": job.id, "kind": job.kind, "payload": job.payload, "attempt": job.attempts}


# ── 끝점 몸통: 문맥 테넌트 안에서 돈다. 검토 환경 가짜 도우미(`fake_helper`)도 이것을 부른다 ──


def do_claim(data: dict[str, Any]) -> dict[str, Any]:
    return {"jobs": [_job(j) for j in jobs.claim()], "map_version": mapping.version()}


def do_map() -> dict[str, Any]:
    return {"version": mapping.version(), "sheets": mapping.helper_sheets()}


def do_begin(job_id: str, data: dict[str, Any]) -> dict[str, Any]:
    job = jobs.begin(job_id, int(data.get("attempt", -1)))
    return {"id": job.id, "status": job.status}


@transaction.atomic
def do_result(job_id: str, data: dict[str, Any]) -> dict[str, Any]:
    outcome = data.get("outcome") or ("done" if data.get("ok") else "failed")
    job = jobs.report(job_id, int(data.get("attempt", -1)), str(outcome), data.get("result") or {})
    if job.kind == Job.Kind.WRITE:
        writes.follow(job)
    elif job.kind == Job.Kind.HEADER:
        headers.follow(job)
    return {"id": job.id, "status": job.status}


def do_snapshot(sheet: str, data: dict[str, Any]) -> dict[str, Any]:
    got = snapshots.receive(sheet, str(data.get("digest", "")), data.get("rows"))
    return {
        "sheet": got.snapshot.sheet,
        "read_at": got.snapshot.read_at.isoformat(),
        "unchanged": got.unchanged,
        "mismatches": got.mismatches,
    }


def _map(request: HttpRequest) -> HttpResponse:
    return JsonResponse(do_map())


sheet_map = helper_api(_map, require_GET)


@helper_api
def claim(request: HttpRequest) -> HttpResponse:
    return JsonResponse(do_claim(_body(request)))


@helper_api
def begin(request: HttpRequest, job_id: str) -> HttpResponse:
    return JsonResponse(do_begin(job_id, _body(request)))


@helper_api
def result(request: HttpRequest, job_id: str) -> HttpResponse:
    return JsonResponse(do_result(job_id, _body(request)))


@helper_api
def snapshot(request: HttpRequest, sheet: str) -> HttpResponse:
    return JsonResponse(do_snapshot(sheet, _body(request)))
