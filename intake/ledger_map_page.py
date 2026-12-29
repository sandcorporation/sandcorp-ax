"""관리자 「장부 칸 맞추기」 화면(`flow.manage`): 읽은 머리 줄마다 종류·머리 줄 번호·id 열·열의 모형
칸을 고르고 확인한다. 맞춤을 두는 것은 `connector.mapping`, AI 제안은 `map_ai`.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TypedDict

from django.contrib.auth.models import User
from django.db import transaction
from django.db.models import QuerySet
from django.http import Http404, HttpRequest, HttpResponse, HttpResponseRedirect, JsonResponse
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from sandcorp_kit.core.context import current_tenant
from sandcorp_kit.perm.check import current_principal

from accounts.access import member_page
from accounts.notices import notify
from axhelper.excel import col_index
from connector import files, headers, jobs, mapping
from connector.common_model import (
    EXTRA_NAME_LIMIT,
    EXTRA_PREFIX,
    FIELDS,
    KINDS,
    ModelField,
)
from connector.models import ColumnMap, Helper, Job, SheetBinding, SheetHeader, Snapshot
from intake import map_ai, shell

MAX_HEADER_ROW = 10
PENDING = (Job.Status.OPEN, Job.Status.LEASED, Job.Status.WRITING)
EXTRA = "extra"  # 모형 칸 고르기의 「추가 칸」 값. 담을 때는 `extra:<이름>`
EXTRA_KIND = "customers"  # 추가 칸을 둘 수 있는 종류
ROLE_TOPICS = {ColumnMap.Role.TWIN: "동명 구분은", ColumnMap.Role.OWNER: "넘길 담당자는"}
NOT_COPIED = "사본을 만들지 못했습니다"


def source_name(source: str) -> str:
    """고른 칸의 출처 이름. 「이전」은 어디서 옮겼는지까지 말한다."""
    if not source:
        return ""
    if source == ColumnMap.Source.MIGRATED:
        return "이전 설정에서 옮김"
    return ColumnMap.Source(source).label


@dataclass
class Row:
    column: str
    header: str
    field: str = ""
    source: str = ""  # `ColumnMap.Source` 값, 고른 칸이 없으면 빈 글
    invalid: bool = False
    role: str = ""  # `ColumnMap.Role` 값
    confirmed_name: str = ""  # 이미 확인된 추가 칸의 이름 — 머리 글이 바뀌어도 그대로다
    role_invalid: bool = False
    headed: bool = True  # 장부에 머리 글이 있는 열 — 없으면 열 글자만 보인다
    field_error: bool = False  # 오류 글을 읽어 주는 고르기 상자
    focus: str = ""  # 오류 뒤 초점이 갈 고르기 상자: "field"·"role"

    @property
    def extra_name(self) -> str:
        return self.confirmed_name or self.header.strip() or f"{self.column}열"

    @property
    def source_label(self) -> str:
        return source_name(self.source)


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
    copy: Snapshot | None = None
    moved: bool = False  # 파일의 머리 줄이 확인한 것과 달라 사본을 바꾸지 않는다
    base: str = ""  # 고르던 값을 얹기 전 선택 상자의 값(JSON) — 폼에 실려 바꾼 칸을 가린다

    @property
    def sig(self) -> str:
        """화면에 보인 머리 줄의 지문 — 확인하는 사이에 다시 읽혔는지 본다."""
        text = json.dumps([self.header.header_row, self.header.values], ensure_ascii=False)
        return hashlib.sha256(text.encode()).hexdigest()[:16]

    @property
    def to_map(self) -> bool:
        """확인한 맞춤이 없거나 머리 줄이 바뀌어 다시 확인해야 한다."""
        return self.binding is None or not self.binding.version or self.moved

    @property
    def fields(self) -> tuple[ModelField, ...]:
        return FIELDS.get(self.kind, ())

    @property
    def takes_extra(self) -> bool:
        return self.kind == EXTRA_KIND


def _rows(header: SheetHeader, binding: SheetBinding | None) -> list[Row]:
    maps = {m.column: m for m in ColumnMap.objects.filter(kind=binding.kind)} if binding else {}
    columns = set(mapping.headed_columns(header))
    columns |= {c for c, m in maps.items() if m.model_field}
    rows = []
    for column in sorted(columns, key=lambda c: (len(c), c)):
        found = maps.get(column)
        text = mapping.header_text(header, column) or (found.header if found else "")
        row = Row(column, text or f"{column}열", headed=bool(text))
        if found and found.model_field:
            row.field, row.source = found.model_field, found.source
            if found.model_field.startswith(EXTRA_PREFIX):
                row.field, row.role = EXTRA, found.role
                row.confirmed_name = found.model_field.removeprefix(EXTRA_PREFIX)
        rows.append(row)
    return rows


def _values(s: Section) -> dict[str, str]:
    """선택 상자에 보이는 값(빈 칸은 뺀다). 키는 폼 이름에서 시트 번호를 뺀 것."""
    found = {"kind": s.kind, "id": s.id_col}
    for r in s.rows:
        found[f"col_{r.column}"], found[f"role_{r.column}"] = r.field, r.role
    return {k: v for k, v in found.items() if v}


def _named(values: Mapping[str, str], i: int) -> dict[str, str]:
    """`_values` 의 키에 시트 번호를 넣은 폼 이름(`col_B` → `col_0_B`)."""
    out = {}
    for key, value in values.items():
        head, _, column = key.partition("_")
        out[f"{head}_{i}_{column}" if column else f"{head}_{i}"] = value
    return out


def _cells(data: Mapping[str, str], i: int) -> set[str]:
    """그 시트의 선택 상자 이름."""
    heads = (f"col_{i}_", f"role_{i}_")
    return {k for k in data if k in (f"kind_{i}", f"id_{i}") or k.startswith(heads)}


def _copies() -> dict[str, Snapshot]:
    return {s.sheet: s for s in Snapshot.objects.select_related("uploaded_by")}


def _waiting() -> QuerySet[Job]:
    """대기 중인 머리 줄 읽기 일감. 도우미가 없으면 읽을 쪽이 없으니 대기도 없다(#386)."""
    if not Helper.objects.exists():
        return Job.objects.none()
    return Job.objects.filter(kind=Job.Kind.HEADER, status__in=PENDING)


def sections() -> list[Section]:
    """읽은 머리 줄마다. DB 업무의 맞춤만 있는 탭은 이 화면에서 다루지 않는다."""
    bindings = list(SheetBinding.objects.order_by("-version", "kind"))
    pending = list(_waiting())
    copies = _copies()
    out = []
    for header in SheetHeader.objects.select_related("file").order_by("tab"):
        here = [b for b in bindings if b.tab == header.tab]
        common = [b for b in here if b.kind in KINDS]
        if here and not common:
            continue
        found: list[SheetBinding | None] = [*common] or [None]
        for binding in found:
            section = Section(header, binding, row_number=str(header.header_row))
            if binding:
                section.kind, section.id_col = binding.kind, binding.id_col
                section.copy = copies.get(binding.kind)
                section.moved = bool(
                    header.file_id and binding.version and mapping.header_moved(binding, header)
                )
            section.rows = _rows(header, binding)
            section.rereading = any(j.payload.get("tab") == header.tab for j in pending)
            section.base = json.dumps(_values(section), ensure_ascii=False)
            out.append(section)
    order = list(KINDS)
    out.sort(key=lambda s: order.index(s.kind) if s.kind in order else len(order))
    return out


@dataclass(frozen=True)
class SavedRow:
    header: str
    column: str
    headed: bool
    field_label: str  # 맞추지 않은 열은 빈 글
    source_label: str
    role_label: str


@dataclass(frozen=True)
class Saved:
    """확인했지만 머리 줄을 아직 읽지 않은 시트 — 보기만 한다."""

    binding: SheetBinding
    rows: list[SavedRow]
    copy: Snapshot | None = None

    @property
    def kind_label(self) -> str:
        return KINDS[self.binding.kind]

    @property
    def takes_extra(self) -> bool:
        return self.binding.kind == EXTRA_KIND


def saved() -> list[Saved]:
    read = SheetHeader.objects.values_list("tab", flat=True)
    found = SheetBinding.objects.filter(kind__in=KINDS, version__gt=0).exclude(tab__in=read)
    order = list(KINDS)
    copies = _copies()
    out = []
    for binding in sorted(found, key=lambda b: order.index(b.kind)):
        labels = {f.name: f.label for f in FIELDS[binding.kind]}
        maps = ColumnMap.objects.filter(kind=binding.kind, confirmed_at__isnull=False)
        rows = [
            SavedRow(
                m.header or f"{m.column}열",
                m.column,
                bool(m.header),
                f"추가 칸 · {m.model_field.removeprefix(EXTRA_PREFIX)}"
                if m.model_field.startswith(EXTRA_PREFIX)
                else labels.get(m.model_field, ""),
                source_name(m.source) if m.model_field else "",
                ColumnMap.Role(m.role).label if m.role else "",
            )
            for m in sorted(maps, key=lambda m: (len(m.column), m.column))
        ]
        out.append(Saved(binding, rows, copies.get(binding.kind)))
    return out


def _posted(data: Mapping[str, str]) -> list[tuple[str, int]]:
    """폼의 시트들 — (탭, 번호)."""
    out = []
    i = 0
    while (tab := data.get(f"tab_{i}")) is not None:
        out.append((tab, i))
        i += 1
    return out


def _match(left: list[Section], tab: str, was: str) -> Section | None:
    """보낸 시트(탭, 맞춰져 있던 종류)에 해당하는 화면의 시트."""
    same = [s for s in left if s.header.tab == tab]
    if not same:
        return None
    return next((s for s in same if (s.binding.kind if s.binding else "") == was), same[0])


def _apply(data: Mapping[str, str], shown: list[Section]) -> list[tuple[int, Section]]:
    """보낸 값을 화면의 시트에 얹는다(폼 차례대로). 그 사이 사라진 시트는 빠진다."""
    left = list(shown)
    out = []
    for tab, i in _posted(data):
        section = _match(left, tab, data.get(f"was_{i}", ""))
        if section is None:
            continue
        left.remove(section)
        kind = data.get(f"kind_{i}", "")
        stored = {r.column: (r.field, r.source) for r in section.rows}
        if kind != section.kind:
            stored = {}
            for row in section.rows:
                row.confirmed_name = row.role = ""
        section.kind = kind if kind in KINDS else ""
        section.row_number = data.get(f"row_{i}", section.row_number)
        section.id_col = data.get(f"id_{i}", "")
        known = {f.name for f in section.fields} | ({EXTRA} if section.takes_extra else set())
        for row in section.rows:
            value = data.get(f"col_{i}_{row.column}")
            if value is None and stored:
                continue  # 보낼 때는 없던 열 — 다시 읽어 새로 생겼다
            row.field = value if value in known else ""
            row.role = data.get(f"role_{i}_{row.column}", "")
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


def _check_extras(s: Section) -> list[str]:
    """추가 칸 이름(길이·겹침)과 역할(추가 칸에만, 역할마다 한 칸). 걸린 줄에 표시한다."""
    errors = []
    extras = [r for r in s.rows if r.field == EXTRA]
    long = [r for r in extras if len(r.extra_name) > EXTRA_NAME_LIMIT]
    if long:
        errors.append(f"{s.header.tab}: 추가 칸 이름은 {EXTRA_NAME_LIMIT}자까지입니다")
        for r in long:
            r.invalid = r.field_error = True
    names: dict[str, list[Row]] = {}
    for r in extras:
        names.setdefault(r.extra_name, []).append(r)
    for name, used in names.items():
        if len(used) > 1:
            errors.append(f"{s.header.tab}: 추가 칸 이름 「{name}」이 둘입니다")
            for r in used:
                r.invalid = r.field_error = True
    stray = [r for r in s.rows if r.role and (r.field != EXTRA or r.role not in ROLE_TOPICS)]
    if stray:
        errors.append(f"{s.header.tab}: 역할은 추가 칸에만 고를 수 있습니다")
        for r in stray:
            r.role_invalid = True
    for role, topic in ROLE_TOPICS.items():
        used = [r for r in extras if r.role == role]
        if len(used) > 1:
            errors.append(f"{s.header.tab}: {topic} 한 칸만 고를 수 있습니다")
            for r in used:
                r.role_invalid = True
    return errors


def _focus_first(posted: list[tuple[int, Section]]) -> None:
    """추가 칸·역할 오류가 있으면 처음 걸린 줄의 고르기 상자에 초점을 둔다. 역할이 겹치면 나중
    줄이 고칠 자리다."""
    for _, s in posted:
        for r in s.rows:
            if r.field_error:
                r.focus = "field"
                return
    for _, s in posted:
        bad = [r for r in s.rows if r.role_invalid]
        if bad:
            bad[-1].focus = "role"
            return


def _check(request: HttpRequest, posted: list[tuple[int, Section]]) -> list[str]:
    errors = []
    taken: dict[str, str] = {}  # 종류 → 먼저 고른 탭
    if len(posted) != len(_posted(request.POST)):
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
                errors.append(f"{tab}: 앱 칸 「{f.label}」{_particle(f.label)} {where}에 겹칩니다")
                for r in used:
                    r.invalid = True
            elif f.required and not used:
                errors.append(f"{tab}: 필수 앱 칸 「{f.label}」{_particle(f.label)} 비었습니다")
        errors += _check_extras(s)
        # 파일의 주문 탭은 id 열이 없어도 된다(그 줄은 중복·지난 주문 판정에만 쓴다).
        optional = s.kind == "orders" and s.header.file_id is not None and not s.id_col
        if s.id_col not in {r.column for r in s.rows} and not optional:
            errors.append(f"{tab}: 코드 열이 비었습니다")
    if not errors and not taken:
        errors.append("맞출 시트의 종류를 고르세요")
    return errors


def _choices(sections_: list[Section]) -> list[mapping.Choice]:
    return [
        mapping.Choice(
            tab=s.header.tab,
            kind=s.kind,
            header_row=s.header.header_row,
            id_col=s.id_col,
            # CSV 는 탭 이름이 파일 이름이라 도우미가 쓰는 탭이 아니다
            from_csv=s.header.file is not None and bool(s.header.file.tab),
            columns=tuple(
                mapping.Column(
                    r.column,
                    mapping.header_text(s.header, r.column),
                    EXTRA_PREFIX + r.extra_name if r.field == EXTRA else r.field,
                    r.role,
                )
                for r in s.rows
            ),
        )
        for s in sections_
        if s.kind
    ]


def _confirm(request: HttpRequest) -> HttpResponse:
    posted = _apply(request.POST, sections())
    errors = _check(request, posted)
    if errors:
        _focus_first(posted)
        return _render(request, [s for _, s in posted], errors=errors)
    choices = _choices([s for _, s in posted])
    assert isinstance(request.user, User)  # member_page 가 로그인을 지킨다
    before = mapping.version()
    with transaction.atomic():
        version = mapping.confirm(choices, {s.header.tab for _, s in posted}, request.user)
        jobs.restamp()
    request.session.pop(_draft_key(), None)
    said = (
        f"판 {version} 그대로 확인됨 · 역할 저장됨" if version == before else f"판 {version} 확인됨"
    )
    copies = files.copy_mapped()
    notify(request, " · ".join([said, *copies.results]))
    if copies.errors:
        return _render(request, sections(), errors=copies.errors, error_title=NOT_COPIED)
    return _back()


def _back() -> HttpResponseRedirect:
    return HttpResponseRedirect(
        reverse("intake:ledger_map", kwargs={"slug": current_tenant().slug})
    )


class Draft(TypedDict):
    """머리 줄을 읽는 동안 세션에 두는, 아직 확인하지 않은 화면 값."""

    version: int
    data: dict[str, str]
    errors: list[str]
    heads: dict[str, list[str]]  # 탭 → 두던 때 화면에 있던 머리 글


def _draft_key() -> str:
    return f"ledger_map_draft:{current_tenant().slug}"


def _heads(shown: list[Section]) -> dict[str, list[str]]:
    return {s.header.tab: [str(v) for v in s.header.values] for s in shown}


def _keep(
    request: HttpRequest,
    errors: list[str] | None = None,
    wrong_rows: tuple[int, ...] = (),
    *,
    heads: dict[str, list[str]],
) -> None:
    """고르던 값을 둔다. 화면이 냈을 때(`base_`)부터 비어 있던 선택 상자는 두지 않는다 — 빈 값이
    뒤에 온 AI 제안을 덮는다(#344). 일부러 비운 칸은 둔다. 잘못 고친 머리 줄 번호(`wrong_rows` 의
    시트)는 두지 않는다. `heads` 는 보낸 화면이 보였던 머리 글."""
    skip = {"csrfmiddlewaretoken", "action", *(f"row_{i}" for i in wrong_rows)}
    data = {
        k: str(v) for k, v in request.POST.items() if k not in skip and not k.startswith("base_")
    }
    for _, i in _posted(data):
        base = _named(json.loads(request.POST.get(f"base_{i}") or "{}"), i)
        for key in _cells(data, i) | set(base):
            value = data.pop(key, "")  # 잠긴 선택 상자는 보내지 않는다 — 빈 값이다
            if value or key in base:  # `base` 에는 값이 있던 칸만 있다
                data[key] = value
    request.session[_draft_key()] = Draft(
        version=mapping.version(), data=data, errors=errors or [], heads=heads
    )


def _drop_moved_columns(
    data: dict[str, str], i: int, before: list[str] | None, header: SheetHeader | None
) -> None:
    """다시 읽어 머리 글이 달라진 열(열이 밀린 것)에 두었던 값은 버린다 — 다른 머리에 붙지 않게."""
    if header is None:
        return
    old = before or []

    def text(values: list[str], column: str) -> str:
        n = col_index(column) - 1
        return str(values[n]).strip() if n < len(values) else ""

    now = [str(v) for v in header.values]
    for key in [k for k in data if k.startswith((f"col_{i}_", f"role_{i}_"))]:
        column = key.rsplit("_", 1)[1]
        if text(old, column) != text(now, column):
            del data[key]
    if f"id_{i}" in data and text(old, data[f"id_{i}"]) != text(now, data[f"id_{i}"]):
        del data[f"id_{i}"]


def _restore(request: HttpRequest, shown: list[Section], reading: bool) -> list[str]:
    """두어 둔 값을 새로 읽은 화면에 얹고 그때의 오류를 한 번 돌려준다. 값은 확인하거나 맞춤 판이
    바뀔 때까지 둔다(#341)."""
    draft: Draft | None = request.session.get(_draft_key())
    if draft is None:
        return []
    if draft["version"] != mapping.version():
        del request.session[_draft_key()]
        return []
    data = dict(draft["data"])
    full: dict[str, str] = {}  # 화면에 얹을 폼 — 새로 읽은 값에 둔 칸을 덮는다
    left = list(shown)
    for tab, i in _posted(data):
        # 번호를 고치지 않은 시트는 새로 읽은 번호를 따른다.
        if data.get(f"row_{i}") == data.get(f"read_{i}"):
            data.pop(f"row_{i}", None)
        _drop_moved_columns(
            data,
            i,
            draft.get("heads", {}).get(tab),
            next((s.header for s in shown if s.header.tab == tab), None),
        )
        kept = {k: data[k] for k in _cells(data, i)}
        section = _match(left, tab, data.get(f"was_{i}", ""))
        if section is None or not (kept or f"row_{i}" in data):
            full[f"tab_{i}"] = ""  # 둔 것이 없는 시트는 새로 읽은 그대로
            continue
        left.remove(section)
        full |= {k: data[k] for k in (f"tab_{i}", f"was_{i}", f"row_{i}") if k in data}
        # 종류가 달라졌으면 새로 읽은 값은 섞지 않는다.
        if data.get(f"kind_{i}", section.kind) == section.kind:
            full |= _named(_values(section), i)
        full |= kept
    _apply(full, shown)
    # 읽기가 끝났으면 밀린 열의 값은 뺀 채 지금 보인 머리 글로 둔다.
    request.session[_draft_key()] = Draft(
        version=draft["version"],
        data=draft["data"] if reading else data,
        errors=[],
        heads=draft.get("heads", {}) if reading else _heads(shown),
    )
    return draft["errors"]


def _ask(tab: str | None = None, header_row: int | None = None) -> None:
    """도우미가 없거나 같은 일감이 이미 대기 중이면 만들지 않는다."""
    payload = {} if tab is None else {"tab": tab, "header_row": header_row}
    if Helper.objects.exists() and not any(j.payload == payload for j in _waiting()):
        headers.request(tab, header_row)


def _reread(request: HttpRequest) -> HttpResponse:
    """번호를 고친 시트가 있으면 그 시트만, 없으면 모든 탭을 다시 읽는다. 파일로 읽은 탭은 저장한
    파일에서 바로, 도우미 탭은 일감으로. 새로고침이 일감을 또 만들지 않게 화면 요청은 값을 두고
    GET 으로 돌린다."""
    shown = sections()
    heads = _heads(shown)
    posted = _apply(request.POST, shown)
    changed: list[str] = []
    errors: list[str] = []
    wrong: list[int] = []

    def read(header: SheetHeader, number: int, i: int | None = None) -> None:
        if header.file is None:
            _ask(header.tab, number)
            return
        try:
            files.reread(header, number)
        except files.FileRejected as e:
            errors.append(str(e))
            if i is not None:
                wrong.append(i)

    for i, s in posted:
        if s.row_number == str(s.header.header_row):
            continue
        number = int(s.row_number) if s.row_number.isdecimal() else 0
        if not 1 <= number <= MAX_HEADER_ROW:
            errors.append(f"{s.header.tab}: 머리 줄 번호는 1~{MAX_HEADER_ROW}입니다")
            wrong.append(i)
            continue
        read(s.header, number, i)
        changed.append(s.header.tab)
    if not changed and not errors:
        for header in SheetHeader.objects.filter(file__isnull=False):
            read(header, header.header_row)
        _ask()
    if "application/json" in request.headers.get("Accept", ""):
        _keep(request, wrong_rows=tuple(wrong), heads=heads)
        return JsonResponse({"tabs": changed, "status": _reading(), "errors": errors})
    _keep(request, errors, tuple(wrong), heads=heads)
    return _back()


def _keep_and_show(request: HttpRequest) -> HttpResponse:
    """고르던 값을 둔 채 화면을 새로 받는다 — 새로고침 단추와, 읽기가 끝난 것을 안 스크립트."""
    before: Draft | None = request.session.get(_draft_key())
    old = before.get("heads", {}) if before else {}
    shown = sections()
    heads = _heads(shown)
    current = {(s.header.tab, s.sig) for s in shown}
    for tab, i in _posted(request.POST):
        # 지문이 다르면 화면을 낸 뒤 새로 읽힌 것 — 두던 때의 머리 글이 화면의 것이다.
        if (tab, request.POST.get(f"sig_{i}")) not in current:
            heads[tab] = old.get(tab, [])
    _keep(request, heads=heads)
    return _back()


def _pending() -> bool:
    return _waiting().exists()


def _state() -> JsonResponse:
    """화면이 되묻는 상태. `wait` 가 거짓이면 읽기는 더 묻지 않는다(끝났거나 도우미가 꺼졌다).
    `ai` 는 AI 제안을 아직 찾는 중인가."""
    pending = _pending()
    response = JsonResponse(
        {
            "pending": pending,
            "wait": pending and not _helper_off(),
            "status": _reading(),
            "ai": map_ai.status().working,
        }
    )
    response["Vary"] = "Accept"
    return response


def _helper_off() -> str:
    helper = Helper.objects.first()
    if helper is None or shell.helper_state().on:
        return ""
    seen = timezone.localtime(helper.seen_at)
    today = seen.date() == timezone.localdate()
    return f"도우미 꺼짐 · 마지막 응답 {seen:{'%H:%M' if today else '%m-%d %H:%M'}}"


def _reading() -> str:
    """대기 중인 머리 줄 읽기. 없으면 빈 글."""
    if not _pending():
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
        line += f" · 확인하면 판 {version + 1}"
    return line


def _recheck() -> list[str]:
    """도우미가 못 쓰는 시트 이름 — 확인한 맞춤과, 맞춤이 없어 쓰기 일감이 기다리는 시트."""
    if not Helper.objects.exists():
        return []
    broken = {*mapping.unusable_kinds(), *jobs.held_sheets()}
    return [label for kind, label in KINDS.items() if kind in broken]


def _render(
    request: HttpRequest,
    shown: list[Section],
    *,
    errors: list[str] | None = None,
    error_title: str = "확인하지 못했습니다",
    reading: str | None = None,
) -> HttpResponse:
    helper = Helper.objects.exists()
    return render(
        request,
        "intake/ledger_map.html",
        shell.context(request, "ledger_map")
        | {
            "sections": shown,
            "saved": saved(),
            "helper": helper,
            "rereadable": helper or any(s.header.file for s in shown),
            "recheck": _recheck(),
            "errors": errors or [],
            "row_focus": any(r.focus for s in shown for r in s.rows),
            "roles": ColumnMap.Role.choices,
            "error_title": error_title,
            "kinds": KINDS,
            "model": {
                kind: [[f.name, f.label + (" (필수)" if f.required else "")] for f in fields]
                + ([[EXTRA, "추가 칸"]] if kind == EXTRA_KIND else [])
                for kind, fields in FIELDS.items()
            },
            "version_line": _version_line(),
            "next_version": mapping.next_version(_choices(shown), {s.header.tab for s in shown}),
            "this_version": mapping.version(),
            "reading": _reading() if reading is None else reading,
            "read_failed": _read_failed(),
            "ai": map_ai.status(),
            "max_row": MAX_HEADER_ROW,
        },
    )


ACTIONS = {"confirm": _confirm, "reread": _reread, "keep": _keep_and_show}


@member_page("flow.manage")
def ledger_map(request: HttpRequest, slug: str) -> HttpResponse:
    if request.method == "POST":
        action = ACTIONS.get(request.POST.get("action", ""))
        if action is None:
            raise Http404
        return action(request)
    if "application/json" in request.headers.get("Accept", ""):
        return _state()
    map_ai.queue(current_principal(request))
    # 상태를 시트보다 먼저 본다 — 사이에 읽기가 끝나면 화면이 한 번 더 물을 뿐이다.
    reading = _reading()
    shown = sections()
    errors = _restore(request, shown, bool(reading))
    return _render(
        request, shown, errors=errors, error_title="머리 줄을 읽지 못했습니다", reading=reading
    )


@member_page("flow.manage")
def ledger_upload(request: HttpRequest, slug: str) -> HttpResponse:
    """장부 파일(.xlsx·CSV)을 올려 머리 줄을 읽는다."""
    if request.method != "POST":
        return _back()
    assert isinstance(request.user, User)  # member_page 가 로그인을 지킨다
    sent = request.FILES.get("file")
    shown = sections()
    heads = _heads(shown)  # 같은 이름의 탭이 바뀌기 전 머리 글
    try:
        if sent is None:
            raise files.FileRejected("파일을 고르세요")
        # 한도를 넘는 파일은 한도 + 1바이트만 읽어도 거절된다.
        data = sent.read(files.MAX_BYTES + 1)
        done = files.upload(current_principal(request), request.user, str(sent.name), data)
    except files.FileRejected as e:
        _apply(request.POST, shown)  # 고르던 값을 둔 화면
        return _render(request, shown, errors=[str(e)], error_title="올리지 못했습니다")
    _keep(request, heads=heads)  # 확인하지 않은 고른 값(#333)
    line = f"{sent.name} 읽음 · 탭 {len(done.tabs)}"
    if done.skipped:
        line += f" · 도우미가 읽은 탭은 그대로: {', '.join(done.skipped)}"
    shown = sections()
    todo: dict[str, int] = {}  # 이번에 담은 탭 가운데 맞출 구역 — 화면 차례의 번호
    for i, s in enumerate(shown):
        if s.header.tab in done.tabs and s.to_map:
            todo.setdefault(s.header.tab, i)
    said = [line, *done.copies.results]
    link = None
    if todo:
        said.append(f"새로 맞출 구역: {', '.join(todo)}")
        tab, i = next(iter(todo.items()))
        link = (f"{tab} 맞추기", f"#lm-{i}-h")  # 새 구역은 화면 밖에 생긴다
    notify(request, " · ".join(said), link=link)
    if done.copies.errors:
        _restore(request, shown, bool(_reading()))
        return _render(request, shown, errors=done.copies.errors, error_title=NOT_COPIED)
    return _back()
