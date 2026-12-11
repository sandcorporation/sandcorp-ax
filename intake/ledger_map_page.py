"""관리자 「장부 칸 맞추기」 화면(`flow.manage`): 읽은 머리 줄마다 종류·머리 줄 번호·id 열·열의 모형
칸을 고르고 확인한다. 맞춤을 두는 것은 `connector.mapping`, AI 제안은 `map_ai`.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field

from django.contrib.auth.models import User
from django.http import Http404, HttpRequest, HttpResponse, HttpResponseRedirect, JsonResponse
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from sandcorp_kit.core.context import current_tenant
from sandcorp_kit.perm.check import current_principal

from accounts.access import member_page
from connector import headers, mapping
from connector.common_model import FIELDS, KINDS, ModelField
from connector.models import ColumnMap, Helper, Job, SheetBinding, SheetHeader
from intake import map_ai, shell

MAX_HEADER_ROW = 10
PENDING = (Job.Status.OPEN, Job.Status.LEASED, Job.Status.WRITING)


@dataclass
class Row:
    column: str
    header: str
    field: str = ""
    source: str = ""  # `ColumnMap.Source` 값, 고른 칸이 없으면 빈 글
    invalid: bool = False

    @property
    def source_label(self) -> str:
        return ColumnMap.Source(self.source).label if self.source else ""


@dataclass
class Section:
    """화면의 시트 하나. 한 탭에 공용 모형 종류가 둘 맞춰져 있으면 둘로 보인다."""

    header: SheetHeader
    binding: SheetBinding | None
    kind: str = ""
    row_number: str = ""
    id_col: str = ""
    rows: list[Row] = field(default_factory=list)
    rereading: bool = False

    @property
    def sig(self) -> str:
        """화면에 보인 머리 줄의 지문 — 확인하는 사이에 다시 읽혔는지 본다."""
        text = json.dumps([self.header.header_row, self.header.values], ensure_ascii=False)
        return hashlib.sha256(text.encode()).hexdigest()[:16]

    @property
    def fields(self) -> tuple[ModelField, ...]:
        return FIELDS.get(self.kind, ())


def _rows(header: SheetHeader, binding: SheetBinding | None) -> list[Row]:
    maps = {m.column: m for m in ColumnMap.objects.filter(kind=binding.kind)} if binding else {}
    columns = set(mapping.headed_columns(header))
    columns |= {c for c, m in maps.items() if m.model_field}
    rows = []
    for column in sorted(columns, key=lambda c: (len(c), c)):
        found = maps.get(column)
        text = mapping.header_text(header, column) or (found.header if found else "")
        row = Row(column, text or f"{column}열")
        if found and found.model_field:
            row.field, row.source = found.model_field, found.source
        rows.append(row)
    return rows


def sections() -> list[Section]:
    """읽은 머리 줄마다. DB 업무의 맞춤만 있는 탭은 이 화면에서 다루지 않는다."""
    bindings = list(SheetBinding.objects.order_by("-version", "kind"))
    pending = list(Job.objects.filter(kind=Job.Kind.HEADER, status__in=PENDING))
    out = []
    for header in SheetHeader.objects.order_by("tab"):
        here = [b for b in bindings if b.tab == header.tab]
        common = [b for b in here if b.kind in KINDS]
        if here and not common:
            continue
        found: list[SheetBinding | None] = [*common] or [None]
        for binding in found:
            section = Section(header, binding, row_number=str(header.header_row))
            if binding:
                section.kind, section.id_col = binding.kind, binding.id_col
            section.rows = _rows(header, binding)
            section.rereading = any(j.payload.get("tab") == header.tab for j in pending)
            out.append(section)
    order = list(KINDS)
    out.sort(key=lambda s: order.index(s.kind) if s.kind in order else len(order))
    return out


def _posted(request: HttpRequest) -> list[tuple[str, int]]:
    """폼의 시트들 — (탭, 번호)."""
    out = []
    i = 0
    while (tab := request.POST.get(f"tab_{i}")) is not None:
        out.append((tab, i))
        i += 1
    return out


def _apply(request: HttpRequest, shown: list[Section]) -> list[tuple[int, Section]]:
    """보낸 값을 화면의 시트에 얹는다(폼 차례대로). 그 사이 사라진 시트는 빠진다."""
    left = list(shown)
    out = []
    for tab, i in _posted(request):
        same = [s for s in left if s.header.tab == tab]
        if not same:
            continue
        binding_kind = request.POST.get(f"was_{i}", "")
        section = next(
            (s for s in same if (s.binding.kind if s.binding else "") == binding_kind), same[0]
        )
        left.remove(section)
        kind = request.POST.get(f"kind_{i}", "")
        stored = {r.column: (r.field, r.source) for r in section.rows}
        if kind != section.kind:
            stored = {}
        section.kind = kind if kind in KINDS else ""
        section.row_number = request.POST.get(f"row_{i}", section.row_number)
        section.id_col = request.POST.get(f"id_{i}", "")
        known = {f.name for f in section.fields}
        for row in section.rows:
            value = request.POST.get(f"col_{i}_{row.column}", "")
            row.field = value if value in known else ""
            before = stored.get(row.column)
            if not row.field:
                row.source = ""
            elif before and before[0] == row.field:
                row.source = before[1]
            else:
                row.source = ColumnMap.Source.ADMIN
        out.append((i, section))
    return out


def _particle(word: str) -> str:
    last = ord(word[-1]) - 0xAC00
    return "이" if 0 <= last <= 11171 and last % 28 else "가"


def _check(request: HttpRequest, posted: list[tuple[int, Section]]) -> list[str]:
    errors = []
    taken: dict[str, str] = {}  # 종류 → 먼저 고른 탭
    if len(posted) != len(_posted(request)):
        errors.append("머리 줄이 바뀌었습니다. 고른 것을 다시 확인하세요")
    for i, s in posted:
        tab = s.header.tab
        if request.POST.get(f"sig_{i}") != s.sig:
            errors.append(f"{tab}: 머리 줄이 바뀌었습니다. 고른 것을 다시 확인하세요")
            continue
        if not s.kind:
            continue
        label = KINDS[s.kind]
        if s.kind in taken:
            errors.append(f"{tab}: 종류 「{label}」{_particle(label)} {taken[s.kind]}와 겹칩니다")
        taken.setdefault(s.kind, tab)
        if s.row_number != str(s.header.header_row):
            errors.append(f"{tab}: 머리 줄 번호를 바꿨으면 머리 줄을 다시 읽어야 합니다")
        for f in s.fields:
            used = [r for r in s.rows if r.field == f.name]
            if len(used) > 1:
                where = " · ".join(f"{r.column}열" for r in used)
                errors.append(
                    f"{tab}: 모형 칸 「{f.label}」{_particle(f.label)} {where}에 겹칩니다"
                )
                for r in used:
                    r.invalid = True
            elif f.required and not used:
                errors.append(f"{tab}: 필수 모형 칸 「{f.label}」{_particle(f.label)} 비었습니다")
        if s.id_col not in {r.column for r in s.rows}:
            errors.append(f"{tab}: id 열이 비었습니다")
    if not errors and not taken:
        errors.append("맞출 시트의 종류를 고르세요")
    return errors


def _confirm(request: HttpRequest) -> HttpResponse:
    posted = _apply(request, sections())
    errors = _check(request, posted)
    if errors:
        return _render(request, [s for _, s in posted], errors=errors)
    choices = [
        mapping.Choice(
            tab=s.header.tab,
            kind=s.kind,
            header_row=s.header.header_row,
            id_col=s.id_col,
            columns=tuple(
                mapping.Column(r.column, mapping.header_text(s.header, r.column), r.field)
                for r in s.rows
            ),
        )
        for _, s in posted
        if s.kind
    ]
    assert isinstance(request.user, User)  # member_page 가 로그인을 지킨다
    version = mapping.confirm(choices, {s.header.tab for _, s in posted}, request.user)
    shell.notify(request, f"판 {version} 확인됨")
    return HttpResponseRedirect(
        reverse("intake:ledger_map", kwargs={"slug": current_tenant().slug})
    )


def _ask(tab: str | None = None, header_row: int | None = None) -> None:
    """같은 일감이 이미 대기 중이면 더 만들지 않는다."""
    payload = {} if tab is None else {"tab": tab, "header_row": header_row}
    waiting = Job.objects.filter(kind=Job.Kind.HEADER, status__in=PENDING)
    if not any(j.payload == payload for j in waiting):
        headers.request(tab, header_row)


def _reread(request: HttpRequest) -> HttpResponse:
    """번호를 고친 시트가 있으면 그 시트만, 없으면 모든 탭을 다시 읽게 한다."""
    posted = _apply(request, sections())
    changed: list[str] = []
    errors = []
    for _, s in posted:
        if s.row_number == str(s.header.header_row):
            continue
        number = int(s.row_number) if s.row_number.isdecimal() else 0
        if not 1 <= number <= MAX_HEADER_ROW:
            errors.append(f"{s.header.tab}: 머리 줄 번호는 1~{MAX_HEADER_ROW}입니다")
            continue
        _ask(s.header.tab, number)
        s.rereading = True
        changed.append(s.header.tab)
    if not changed and not errors:
        _ask()
    if "application/json" in request.headers.get("Accept", ""):
        return JsonResponse({"tabs": changed, "status": _reading(), "errors": errors})
    if not posted:
        return _render(request, sections())
    return _render(
        request,
        [s for _, s in posted],
        errors=errors,
        error_title="머리 줄을 읽지 못했습니다",
    )


def _helper_off() -> str:
    helper = Helper.objects.first()
    if helper is None:
        return "도우미 없음"
    if shell.helper_state().on:
        return ""
    seen = timezone.localtime(helper.seen_at)
    today = seen.date() == timezone.localdate()
    return f"도우미 꺼짐 · 마지막 응답 {seen:{'%H:%M' if today else '%m-%d %H:%M'}}"


def _reading() -> str:
    """대기 중인 머리 줄 읽기. 없으면 빈 글."""
    if not Job.objects.filter(kind=Job.Kind.HEADER, status__in=PENDING).exists():
        return ""
    off = _helper_off()
    return f"머리 줄 읽기 대기 · {off}" if off else "머리 줄 읽기 일감 보냄 · 도우미 대기"


def _read_failed() -> str:
    """마지막 머리 줄 읽기가 실패했으면 그 까닭."""
    last = Job.objects.filter(kind=Job.Kind.HEADER).order_by("-created_at", "-id").first()
    if last is None or last.status != Job.Status.FAILED:
        return ""
    return str(last.result.get("error") or "도우미 오류")


def _version_line() -> str:
    version = mapping.version()
    if not version:
        line = "맞춤 없음"
    else:
        at = (
            ColumnMap.objects.filter(kind__in=KINDS, confirmed_at__isnull=False)
            .order_by("-confirmed_at")
            .values_list("confirmed_at", flat=True)
            .first()
        )
        line = f"판 {version} 확인됨"
        if at:
            line += f" · {timezone.localtime(at):%m-%d}"
    if mapping.proposed():
        line += f" · 제안 판 {version + 1} 확인 전"
    return line


def _render(
    request: HttpRequest,
    shown: list[Section],
    *,
    errors: list[str] | None = None,
    error_title: str = "확인하지 못했습니다",
) -> HttpResponse:
    return render(
        request,
        "intake/ledger_map.html",
        shell.context(request, "ledger_map")
        | {
            "sections": shown,
            "errors": errors or [],
            "error_title": error_title,
            "kinds": KINDS,
            "model": {
                kind: [[f.name, f.label + (" (필수)" if f.required else "")] for f in fields]
                for kind, fields in FIELDS.items()
            },
            "version_line": _version_line(),
            "next_version": mapping.version() + 1,
            "reading": _reading(),
            "read_failed": _read_failed(),
            "ai": map_ai.status(),
            "max_row": MAX_HEADER_ROW,
        },
    )


ACTIONS = {"confirm": _confirm, "reread": _reread}


@member_page("flow.manage")
def ledger_map(request: HttpRequest, slug: str) -> HttpResponse:
    if request.method == "POST":
        action = ACTIONS.get(request.POST.get("action", ""))
        if action is None:
            raise Http404
        return action(request)
    map_ai.queue(current_principal(request))
    return _render(request, sections())
