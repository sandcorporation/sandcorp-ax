"""장부 칸 맞추기의 AI 제안: 읽은 머리 글만 보내 시트→종류, 열→모형 칸, id 열을 묻는다.

답은 제안(`connector.mapping.propose`)으로만 담긴다. 화면이 열릴 때 아직 묻지 않은 탭이 있으면
Outbox 일감 하나를 남긴다(`queue`) — 한 번 물은 머리 줄은 다시 읽기 전에는 묻지 않으므로, 관리자가
맞추지 않기로 한 탭에 제안이 되살아나지 않는다. 머리 줄 번호는 도우미가 읽은 줄이다.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict

from django.db import transaction
from django.db.models import QuerySet
from sandcorp_kit.ai import prompts
from sandcorp_kit.ai import service as ai
from sandcorp_kit.ai.models import AiRun
from sandcorp_kit.ai.providers import JSON
from sandcorp_kit.core import outbox
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import current_tenant
from sandcorp_kit.core.models import Outbox
from sandcorp_kit.core.principal import Principal

from connector import mapping
from connector.common_model import FIELDS, KINDS
from connector.models import ColumnMap, SheetHeader
from intake.ai import (
    ATTEMPTS,
    JOB_FAILED,
    LIMITED,
    NO_ANSWER,
    STOPPED,
    WAITING,
    Status,
    principal_from,
    usage_recorded,
)
from intake.models import LedgerEntry
from orders.catalog import norm

PURPOSE = "intake.map_fill"
# 프롬프트 판은 첫 실행 때 DB 에 저장돼 코드의 기본값을 고쳐도 닿지 않는다 — 고치면 키도 바꾼다.
PROMPT = "intake.map_fill.2"
NOTHING = "AI 칸 제안 없음"
TOPIC = "intake.map.suggest"

_LETTER: dict[str, JSON] = {"type": "string", "description": "열 글자(A, B, …)"}

prompts.default_prompt(
    PROMPT,
    system=(
        "엑셀 장부의 시트마다 머리 줄을 보고, 시트가 어느 종류인지와 각 열이 어느 모형 칸인지 "
        "고른다. 목록에 있는 종류·칸 키만 쓴다. 확실하지 않은 시트와 열은 뺀다. "
        "id_column 은 줄마다 다른 코드가 담긴 열이다. "
        "열은 「B: 상호」의 B 처럼 열 글자로만 답하고 머리 글을 쓰지 않는다."
    ),
    template="종류와 모형 칸(키: 이름):\n{{ model }}\n\n시트:\n{{ sheets }}",
    params={"max_tokens": 2048},
    output_schema={
        "type": "object",
        "required": ["sheets"],
        "properties": {
            "sheets": {
                "type": "array",
                "items": {
                    "type": "object",
                    "required": ["tab", "kind", "columns"],
                    "properties": {
                        "tab": {"type": "string"},
                        "kind": {"type": "string"},
                        "id_column": {**_LETTER, "type": ["string", "null"]},
                        "columns": {
                            "type": "array",
                            "items": {
                                "type": "object",
                                "required": ["column", "field"],
                                "properties": {
                                    "column": _LETTER,
                                    "field": {"type": "string"},
                                },
                            },
                        },
                    },
                },
            }
        },
    },
)


def _headers() -> dict[str, SheetHeader]:
    return {h.tab: h for h in SheetHeader.objects.order_by("tab")}


def _mark(target: mapping.Wanted) -> str:
    """탭 하나에 물을 것의 지문. 읽은 시각은 넣지 않는다 — 머리 줄이 그대로면 다시 읽어도 묻지 않아,
    관리자가 맞추지 않기로 한 탭에 제안이 되살아나지 않는다."""
    h = target.header
    text = json.dumps([h.tab, h.header_row, h.values, target.kind], ensure_ascii=False)
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def _rows() -> QuerySet[Outbox]:
    return Outbox.objects.filter(tenant=current_tenant(), topic=TOPIC)


def _variables(targets: list[mapping.Wanted]) -> dict[str, str]:
    model = "\n".join(
        f"{kind}({label}): " + ", ".join(f"{f.name}: {f.label}" for f in FIELDS[kind])
        for kind, label in KINDS.items()
    )
    sheets = []
    for t in targets:
        columns = ", ".join(f"{c}: {mapping.header_text(t.header, c)}" for c in t.columns)
        fixed = f" (종류 {t.kind} 로 정해짐)" if t.kind else ""
        sheets.append(f"- {t.header.tab}{fixed}: {columns}")
    return {"model": model, "sheets": "\n".join(sheets)}


def _column(target: mapping.Wanted, said: str) -> str:
    """답의 열 → 열 글자. 머리 줄 폭 안의 열 글자면 그대로다(머리 글이 「A」「B」인 장부).
    아니면 구하는 열 가운데 그 머리 글이 하나뿐인 열(공백·대소문자 무시). 못 정하면 빈 글."""
    letter = said.strip().upper()
    if letter in {mapping.column_letter(i) for i in range(len(target.header.values))}:
        return letter
    same = [c for c in target.columns if norm(mapping.header_text(target.header, c)) == norm(said)]
    return same[0] if len(same) == 1 else ""


def _store(targets: list[mapping.Wanted], answer: object) -> dict[str, int]:
    """답을 제안으로 담는다. 물은 탭마다 담은 칸 수."""
    by_tab = {(t.header.tab, t.kind): t for t in targets}
    found = {t.header.tab: 0 for t in targets}
    sheets = answer.get("sheets") if isinstance(answer, dict) else None
    for sheet in sheets if isinstance(sheets, list) else []:
        if not isinstance(sheet, dict):
            continue
        tab, kind = str(sheet.get("tab")), str(sheet.get("kind"))
        target = by_tab.get((tab, kind)) or by_tab.get((tab, ""))
        columns = sheet.get("columns")
        if target is None or not isinstance(columns, list):
            continue
        said = [(str(c.get("column")), str(c.get("field"))) for c in columns if isinstance(c, dict)]
        # 같은 열을 가리키면 뒤의 것이 남는다 — 열 글자로 온 답을 뒤에 둔다
        said.sort(key=lambda x: _column(target, x[0]) == x[0].strip().upper())
        fields = {_column(target, column): field for column, field in said}
        id_col = _column(target, str(sheet.get("id_column") or ""))
        found[tab] += mapping.propose(target, kind, id_col, fields)
    return found


def queue(principal: Principal) -> None:
    """아직 묻지 않은 탭이 있으면 일감 하나. 어긋난 제안은 먼저 지운다."""
    headers = _headers()
    with transaction.atomic():
        mapping.drop_stale_proposals(headers)
        asked = {
            m for payload in _rows().values_list("payload", flat=True) for m in payload["marks"]
        }
        marks = [m for t in mapping.wanted(headers) if (m := _mark(t)) not in asked]
        if marks:
            payload = {
                "marks": marks,
                "principal": {**asdict(principal), "scopes": sorted(principal.scopes)},
            }
            text = json.dumps([current_tenant().pk, marks], default=str)
            key = hashlib.sha256(text.encode()).hexdigest()[:40]
            outbox.enqueue(TOPIC, payload, idempotency_key=key, max_attempts=ATTEMPTS)


class SuggestHandler:
    """Outbox `intake.map.suggest` 처리기."""

    def send(self, row: Outbox) -> None:
        # 일감을 남긴 뒤 머리 줄이 바뀐 탭은 빠진다 — 그 머리 줄의 일감이 따로 생긴다.
        targets = [t for t in mapping.wanted(_headers()) if _mark(t) in row.payload["marks"]]
        if not targets:
            return
        principal = principal_from(row.payload["principal"])
        run = ai.run(
            principal,
            PURPOSE,
            variables=_variables(targets),
            prompt_key=PROMPT,
            input_ref=f"ledger-map:{row.idempotency_key}",
        )
        if run.status == AiRun.Status.BUDGET_EXCEEDED:
            return
        with transaction.atomic():  # 제안이 담긴 탭은 다시 묻지 않는다 — 원장 줄과 함께 남긴다
            found = _store(targets, (run.output or {}).get("json"))
            entry = LedgerEntry.objects.create(
                at=now(),
                action=LedgerEntry.Action.AI_SUGGESTED,
                actor_id=int(principal.user_id) if principal.user_id else None,
                data={
                    "run": run.pk,
                    "status": run.status,
                    "cost_usd": str(run.cost_usd),
                    "found": sum(found.values()),
                    "empty": [tab for tab, added in found.items() if not added],
                },
            )
        usage_recorded(entry.at)

    def lookup(self, row: Outbox) -> outbox.Seen:
        return outbox.Seen.NOT_FOUND

    def failed(self, row: Outbox, error: str) -> None:
        return None


def _empty(row: Outbox, run: AiRun) -> list[str]:
    """그 실행에서 칸 제안이 하나도 담기지 않은 탭. 그 뒤에 맞춤을 확인했으면 말할 것이 없다."""
    if ColumnMap.objects.filter(confirmed_at__gt=row.created_at).exists():
        return []
    entry = LedgerEntry.objects.filter(
        action=LedgerEntry.Action.AI_SUGGESTED, data__run=run.pk
    ).first()
    return [str(tab) for tab in entry.data.get("empty", [])] if entry else []


def status() -> Status:
    """가장 최근 제안 일감의 상태."""
    row = (
        Outbox.objects.filter(tenant=current_tenant(), topic=TOPIC).order_by("-created_at").first()
    )
    if row is None:
        return Status()
    if row.status in WAITING:
        return Status(working=True)
    if row.status in STOPPED:
        return Status(reason=JOB_FAILED)
    run = (
        AiRun.objects.filter(input_ref=f"ledger-map:{row.idempotency_key}").order_by("-pk").first()
    )
    if run is None:
        return Status()
    if run.status == AiRun.Status.OK:
        empty = _empty(row, run)
        return Status(reason=f"{NOTHING} · {', '.join(empty)}") if empty else Status()
    return Status(reason=LIMITED if run.status == AiRun.Status.BUDGET_EXCEEDED else NO_ANSWER)
