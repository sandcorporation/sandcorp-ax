"""도우미 끝점(`/helper/…`). 기계 자격(Bearer)만 쓰고 사람 세션은 못 쓴다."""

from __future__ import annotations

import gzip
import io
import json
from collections.abc import Callable
from functools import wraps
from typing import Any

from django.http import HttpRequest, HttpResponse, JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.errors import InvalidArgs, NotPermitted
from sandcorp_kit.perm.check import current_principal, require

from connector import clients, jobs, snapshots
from connector.models import Helper

type View = Callable[..., HttpResponse]


def helper_api(view: View) -> View:
    @csrf_exempt
    @require_POST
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


@helper_api
def claim(request: HttpRequest) -> HttpResponse:
    return JsonResponse({"jobs": [_job(j) for j in jobs.claim()]})


@helper_api
def result(request: HttpRequest, job_id: str) -> HttpResponse:
    data = _body(request)
    job = jobs.report(
        job_id, int(data.get("attempt", -1)), bool(data.get("ok")), data.get("result") or {}
    )
    return JsonResponse({"id": job.id, "status": job.status})


@helper_api
def snapshot(request: HttpRequest, sheet: str) -> HttpResponse:
    data = _body(request)
    got = snapshots.receive(sheet, str(data.get("digest", "")), data.get("rows"))
    return JsonResponse(
        {
            "sheet": got.snapshot.sheet,
            "read_at": got.snapshot.read_at.isoformat(),
            "unchanged": got.unchanged,
            "mismatches": got.mismatches,
        }
    )
