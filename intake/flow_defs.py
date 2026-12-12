"""운영자 「업무 정의」: DB 업무 정의 새로 만들기·고치기와 받는 주소 발급.

정의는 테넌트 소속이고 우리 운영자만 만든다. 고친 정의는 그 뒤 받는 건부터(`Paste.spec`).
받는 곳·보내는 곳 아래에 관리자가 고를 수 있는 메일 길(허용 받기·보내기 경로)을 고른다. 길 목록은
메일 서비스가 준다(`mailgate.service.inlets`·`outlets`). 메일 서비스 길(`forward`·`ours`)이 연결되지
않았으면 「연결 안 됨」으로 고를 수 없다. 메일함 길(받기 `mailbox`·보내기 `customer`)은 테넌트
관리자가 메일 연결(키트 `mailbox`)로 쓰는 길이라 메일 서비스 연결과 상관없이 고른다(명세 #101).
관리자 설정이 지금 쓰는 길은 허용에서 뺄 수 없다.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from django.conf import settings
from django.db import transaction
from django.http import Http404, HttpRequest, HttpResponse, HttpResponseRedirect, QueryDict
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Tenant

from accounts.access import operator_page
from intake import flows
from intake.models import FlowDef, FlowSettings
from mailgate import inbound
from mailgate import service as mail

KEY_RE = re.compile(r"^[a-z][a-z0-9_]*$")
TYPES = (("short", "짧은 글"), ("long", "긴 글"), ("list", "값 목록"))
NOT_CONNECTED = "연결 안 됨"
SAVED_KEY = "ax_def_saved"


MAILBOX_ROUTES = frozenset({"mailbox", "customer"})
"""메일함 길 — 연결은 관리자 메일 연결 화면 몫이라 정의 단계에서 막지 않는다."""

IN_USE = "「{label}」 길은 관리자 설정이 쓰고 있어 뺄 수 없습니다."


@dataclass(frozen=True)
class Choice:
    """받는 곳·보내는 곳·메일 길 하나: 폼 값, 이름, 고를 수 있나."""

    value: str
    label: str
    connected: bool = True


def _routes(routes: tuple[mail.Route, ...] | None, labels: Mapping[Any, str]) -> list[mail.Route]:
    if routes is None:  # 메일 서비스를 설정하지 않은 설치: 모든 메일 길이 연결 안 됨
        return [mail.Route(k, v, False) for k, v in labels.items()]
    return list(routes)


def sources() -> list[Choice]:
    return [Choice(v, str(label)) for v, label in FlowDef.Source.choices]


def targets() -> list[Choice]:
    return [Choice(v, str(label)) for v, label in FlowDef.Target.choices]


def _configured() -> bool:
    return bool(getattr(settings, "AX_MAIL_SERVICE", ""))


def _choice(r: mail.Route) -> Choice:
    return Choice(r.kind, r.label, r.connected or r.kind in MAILBOX_ROUTES)


def inlets() -> list[Choice]:
    """허용 받기 경로 후보(`InletKind`)."""
    routes = _routes(mail.inlets() if _configured() else None, mail.INLET_LABELS)
    return [_choice(r) for r in routes]


def outlets() -> list[Choice]:
    """허용 보내기 경로 후보(`OutletKind`)."""
    routes = _routes(mail.outlets() if _configured() else None, mail.OUTLET_LABELS)
    return [_choice(r) for r in routes]


@dataclass
class Row:
    """칸 한 줄. `id` 는 저장된 칸의 이름표(초안 키) — 새 칸은 빈 값, 저장 때 붙인다."""

    id: str = ""
    name: str = ""
    type: str = "short"
    values: str = ""  # 쉼표로 나눔

    def value_list(self) -> list[str]:
        return [v.strip() for v in self.values.split(",") if v.strip()]


@dataclass
class Draft:
    """폼 값 그대로(검사 전)."""

    name: str = ""
    key: str = ""
    source: str = "paste"
    target: str = "excel"
    ai: str = ""
    rows: list[Row] = field(default_factory=lambda: [Row()])
    inlets: list[str] = field(default_factory=list)
    outlets: list[str] = field(default_factory=list)

    @classmethod
    def of(cls, d: FlowDef) -> Draft:
        rows = [
            Row(f["id"], f["name"], f["type"], ", ".join(f.get("values") or [])) for f in d.fields
        ]
        return cls(
            d.name,
            d.key,
            d.source,
            d.target,
            d.ai,
            rows or [Row()],
            list(d.inlets),
            list(d.outlets),
        )

    @classmethod
    def from_post(cls, post: QueryDict) -> Draft:
        ids, names = post.getlist("fid"), post.getlist("fname")
        types, values = post.getlist("ftype"), post.getlist("fvalues")
        rows = [
            Row(
                ids[i] if i < len(ids) else "",
                names[i].strip(),
                types[i] if i < len(types) else "short",
                values[i] if i < len(values) else "",
            )
            for i in range(len(names))
        ]
        return cls(
            name=str(post.get("name", "")).strip(),
            key=str(post.get("key", "")).strip(),
            source=str(post.get("source", "")),
            target=str(post.get("target", "")),
            ai=str(post.get("ai", "")).strip(),
            rows=rows,
            inlets=list(dict.fromkeys(post.getlist("inlets"))),
            outlets=list(dict.fromkeys(post.getlist("outlets"))),
        )


def validate(draft: Draft, *, editing: FlowDef | None = None) -> dict[str, str]:
    """칸 오류(폼 이름 → 말). 키는 테넌트 안 유일, 코드 업무 키와 같으면 거부. 문맥 테넌트."""
    errors: dict[str, str] = {}
    if not draft.name:
        errors["name"] = "이름을 넣으세요."
    if editing is None:
        if not draft.key:
            errors["key"] = "키를 넣으세요."
        elif not KEY_RE.match(draft.key) or len(draft.key) > 32:
            errors["key"] = "영어 소문자·숫자·밑줄만, 32자까지 씁니다."
        elif draft.key in flows.code_keys():
            errors["key"] = f"「{draft.key}」는 코드 업무 키입니다. 다른 키를 쓰세요."
        elif FlowDef.objects.filter(key=draft.key).exists():
            errors["key"] = f"「{draft.key}」 키를 이미 씁니다. 다른 키를 쓰세요."
    for name, choices in (("source", sources()), ("target", targets())):
        if getattr(draft, name) not in {c.value for c in choices}:
            errors[name] = "고르세요."
    if draft.source == FlowDef.Source.MAIL and not settings.AX_MAIL_INBOUND_DOMAIN:
        errors["source"] = "받는 주소 도메인이 설정되지 않았습니다."
    errors |= _routes_errors(draft, editing)
    if not draft.rows:
        errors["rows"] = "칸을 하나 이상 두세요."
    seen: set[str] = set()
    for i, row in enumerate(draft.rows):
        if not row.name:
            errors[f"fn{i}"] = "칸 이름을 넣으세요."
        elif row.name in seen:
            errors[f"fn{i}"] = "같은 이름의 칸이 있습니다."
        seen.add(row.name)
        if row.type not in dict(TYPES):
            errors[f"ft{i}"] = "종류를 고르세요."
        elif row.type == "list" and not row.value_list():
            errors[f"fv{i}"] = "값 목록이 비었습니다. 쉼표로 나눠 넣으세요."
    return errors


def _route_error(
    chosen: list[str], choices: list[Choice], *, needed: bool, before: list[str], in_use: str
) -> str:
    known = {c.value: c for c in choices}
    for value in chosen:
        c = known.get(value)
        if c is None:
            return "고를 수 없는 길입니다."
        if not c.connected and value not in before:  # 이미 허용한 길은 연결이 끊겨도 남긴다
            return f"{c.label}: {NOT_CONNECTED}"
    if in_use and in_use in before and in_use not in chosen:
        label = known[in_use].label if in_use in known else in_use
        return IN_USE.format(label=label)
    if needed and not chosen:
        return "하나 이상 고르세요."
    return ""


def _routes_errors(draft: Draft, editing: FlowDef | None) -> dict[str, str]:
    """허용 경로 칸 오류. 관리자 설정이 쓰는 길은 받는 곳·보내는 곳을 바꿔도 빼지 못한다."""
    s = FlowSettings.current(editing.key) if editing else None
    pairs = (
        ("inlets", inlets(), draft.source == FlowDef.Source.MAIL, "mail_route"),
        ("outlets", outlets(), draft.target == FlowDef.Target.MAIL_REPLY, "reply_route"),
    )
    errors = {}
    for name, choices, needed, route in pairs:
        error = _route_error(
            getattr(draft, name),
            choices,
            needed=needed,
            before=list(getattr(editing, name)) if editing else [],
            in_use=getattr(s, route) if s else "",
        )
        if error:
            errors[name] = error
    return errors


def _fields(rows: list[Row], before: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """칸 이름표는 한 번 붙이면 그대로 — 새 칸은 지금까지 쓴 번호 다음."""
    known = {str(f["id"]) for f in before}
    used = [int(x[1:]) for x in known if x[1:].isdigit()]
    n = max(used, default=0)
    out = []
    for row in rows:
        fid = row.id if row.id in known else ""
        if not fid:
            n += 1
            fid = f"f{n}"
        values = row.value_list() if row.type == "list" else []
        out.append({"id": fid, "name": row.name, "type": row.type, "values": values})
    return out


@transaction.atomic
def save(draft: Draft, editing: FlowDef | None = None) -> FlowDef:
    """검사를 마친 값을 저장. 새 정의는 꺼짐으로, 메일로 받으면 받는 주소가 없을 때 발급."""
    d = editing or FlowDef(key=draft.key)
    d.name, d.source, d.target, d.ai = draft.name, draft.source, draft.target, draft.ai
    d.inlets, d.outlets = draft.inlets, draft.outlets
    d.fields = _fields(draft.rows, list(d.fields or []))
    d.updated_at = now()
    d.save()
    s = FlowSettings.current(d.key)
    if editing is None:
        s.enabled = False
    # 관리자가 아직 고르지 않았으면(또는 허용에서 빠졌으면) 허용된 첫 길
    if s.mail_route not in d.inlets:
        s.mail_route = d.inlets[0] if d.inlets else ""
    if s.reply_route not in d.outlets:
        s.reply_route = d.outlets[0] if d.outlets else ""
    s.save()
    if d.source == FlowDef.Source.MAIL and inbound.active(d.key) is None:
        inbound.issue(d.key)
    return d


def _edit(request: HttpRequest, draft: Draft) -> Draft:
    """「칸 더하기」·「칸 빼기」 — 저장하지 않고 폼만 다시 그린다."""
    action = request.POST.get("action", "")
    if action == "add":
        draft.rows.append(Row())
    elif action.startswith("remove-") and action[7:].isdigit():
        i = int(action[7:])
        if 0 <= i < len(draft.rows) and len(draft.rows) > 1:
            draft.rows.pop(i)
    return draft


_SPOTS = (
    ("name", "이름", "d-name"),
    ("key", "키", "d-key"),
    ("source", "받는 곳", "f-source"),
    ("inlets", "허용 받기 경로", "f-inlets"),
    ("target", "보내는 곳", "f-target"),
    ("outlets", "허용 보내기 경로", "f-outlets"),
    ("rows", "칸", "e-rows"),
)


def _error_links(errors: dict[str, str], count: int) -> list[tuple[str, str]]:
    """오류 요약의 칸 링크 — 틀린 칸 이름과 그 칸의 자리(#131-14). 폼 순서."""
    found = [(label, spot) for key, label, spot in _SPOTS if key in errors]
    for i in range(count):
        for key, label in (("fn", "칸 이름"), ("ft", "종류"), ("fv", "값 목록")):
            if f"{key}{i}" in errors:
                found.append((f"{i + 1}번 칸 {label}", f"{key}{i}"))
    return found


def _form(
    request: HttpRequest,
    tenant: Tenant,
    draft: Draft,
    errors: dict[str, str],
    editing: FlowDef | None,
    status: int = 200,
) -> HttpResponse:
    rows = [
        {
            "i": i,
            "row": row,
            "name_e": errors.get(f"fn{i}", ""),
            "type_e": errors.get(f"ft{i}", ""),
            "values_e": errors.get(f"fv{i}", ""),
        }
        for i, row in enumerate(draft.rows)
    ]
    context = {
        "tenant": tenant,
        "error_links": _error_links(errors, len(draft.rows)),
        "draft": draft,
        "rows": rows,
        "errors": errors,
        "editing": editing,
        "sources": sources(),
        "targets": targets(),
        "inlets": inlets(),
        "outlets": outlets(),
        "types": TYPES,
        "flows": flow_rows(),
    }
    return render(request, "intake/ops_def.html", context, status=status)


def _handle(request: HttpRequest, tenant: Tenant, editing: FlowDef | None) -> HttpResponse:
    if request.method != "POST":
        draft = Draft.of(editing) if editing else Draft()
        return _form(request, tenant, draft, {}, editing)
    draft = Draft.from_post(request.POST)
    if editing is not None:
        draft.key = editing.key
    if request.POST.get("action", "save") != "save":
        return _form(request, tenant, _edit(request, draft), {}, editing)
    errors = validate(draft, editing=editing)
    if errors:
        return _form(request, tenant, draft, errors, editing, status=400)
    saved = save(draft, editing)
    request.session[SAVED_KEY] = "저장했습니다."
    url = reverse("ops_def", kwargs={"slug": tenant.slug, "key": saved.key})
    return HttpResponseRedirect(url, status=303)


@dataclass(frozen=True)
class FlowRow:
    """운영자 표의 업무 한 줄."""

    flow: flows.Flow
    configured: bool
    settings: FlowSettings
    skip: list[str]


def flow_rows() -> list[FlowRow]:
    """문맥 테넌트의 업무(코드 + 정의)와 그 설정."""
    rows = []
    for f in flows.available():
        s = FlowSettings.current(f.key)
        skip = [x.label for x in f.fields if x.name in s.ai_skip]
        rows.append(FlowRow(f, bool(f.spec), s, skip))
    return rows


@operator_page
def new_def(request: HttpRequest, slug: str) -> HttpResponse:
    tenant = get_object_or_404(Tenant, slug=slug)
    with with_tenant(tenant):
        return _handle(request, tenant, None)


@operator_page
def edit_def(request: HttpRequest, slug: str, key: str) -> HttpResponse:
    tenant = get_object_or_404(Tenant, slug=slug)
    with with_tenant(tenant):
        editing = FlowDef.objects.filter(key=key).first()
        if editing is None:
            raise Http404
        return _handle(request, tenant, editing)


@operator_page
def show_def(request: HttpRequest, slug: str, key: str) -> HttpResponse:
    tenant = get_object_or_404(Tenant, slug=slug)
    with with_tenant(tenant):
        d = FlowDef.objects.filter(key=key).first()
        if d is None:
            raise Http404
        context = {
            "tenant": tenant,
            "d": d,
            "source": _shown(
                d.get_source_display(), d.inlets if d.source == "mail" else [], mail.INLET_LABELS
            ),
            "target": _shown(
                d.get_target_display(),
                d.outlets if d.target == "mail_reply" else [],
                mail.OUTLET_LABELS,
            ),
            "settings": FlowSettings.current(d.key),
            "address": inbound.active(d.key),
            "flows": flow_rows(),
            "saved": request.session.pop(SAVED_KEY, ""),
        }
        return render(request, "intake/ops_def_saved.html", context)


def _shown(base: str, allowed: list[str], labels: Mapping[Any, str]) -> str:
    """「메일 · 자동 전달, 연결 메일함」 꼴. 허용 경로가 없으면 이름만."""
    names = ", ".join(labels.get(k, k) for k in allowed)
    return f"{base} · {names}" if names else base
