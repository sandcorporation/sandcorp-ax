"""운영자 「업무 정의」: DB 업무 정의 새로 만들기·고치기와 받는 주소 발급.

정의는 테넌트 소속이고 우리 운영자만 만든다. 고친 정의는 그 뒤 받는 건부터(`Paste.spec`).
받는 곳·보내는 곳의 메일 길은 메일 서비스가 주는 길 목록(`mailgate.service.inlets`·`outlets`)에서
고르고, 연결되지 않은 길은 「연결 안 됨」으로 고를 수 없다.
"""

from __future__ import annotations

import re
import secrets
import string
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from django.conf import settings
from django.db import transaction
from django.http import Http404, HttpRequest, HttpResponse, HttpResponseRedirect, QueryDict
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import current_tenant, with_tenant
from sandcorp_kit.core.models import Tenant

from accounts.access import operator_page
from intake import flows
from intake.models import FlowDef, FlowSettings
from mailgate import service as mail
from mailgate.models import InboundAddress

KEY_RE = re.compile(r"^[a-z][a-z0-9_]*$")
TYPES = (("short", "짧은 글"), ("long", "긴 글"), ("list", "값 목록"))
NOT_CONNECTED = "연결 안 됨"
ADDRESS_CHARS = string.ascii_lowercase + string.digits
SAVED_KEY = "ax_def_saved"


@dataclass(frozen=True)
class Choice:
    """받는 곳·보내는 곳 하나: 폼 값(`mail:forward` 꼴), 이름, 고를 수 있나."""

    value: str
    label: str
    connected: bool = True


def _routes(routes: tuple[mail.Route, ...] | None, labels: Mapping[Any, str]) -> list[mail.Route]:
    if routes is None:  # 메일 서비스를 설정하지 않은 설치: 모든 메일 길이 연결 안 됨
        return [mail.Route(k, v, False) for k, v in labels.items()]
    return list(routes)


def sources() -> list[Choice]:
    configured = bool(getattr(settings, "AX_MAIL_SERVICE", ""))
    routes = _routes(mail.inlets() if configured else None, mail.INLET_LABELS)
    mails = [Choice(f"mail:{r.kind}", f"메일 · {r.label}", r.connected) for r in routes]
    return [Choice("paste", "붙여넣기"), *mails]


def targets() -> list[Choice]:
    configured = bool(getattr(settings, "AX_MAIL_SERVICE", ""))
    routes = _routes(mail.outlets() if configured else None, mail.OUTLET_LABELS)
    mails = [Choice(f"mail_reply:{r.kind}", f"메일 답장 · {r.label}", r.connected) for r in routes]
    return [Choice("excel", "엑셀"), *mails]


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

    @classmethod
    def of(cls, d: FlowDef) -> Draft:
        source = f"mail:{d.inlet}" if d.source == FlowDef.Source.MAIL else "paste"
        target = f"mail_reply:{d.outlet}" if d.target == FlowDef.Target.MAIL_REPLY else "excel"
        rows = [
            Row(f["id"], f["name"], f["type"], ", ".join(f.get("values") or [])) for f in d.fields
        ]
        return cls(d.name, d.key, source, target, d.ai, rows or [Row()])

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
        chosen = next((c for c in choices if c.value == getattr(draft, name)), None)
        if chosen is None:
            errors[name] = "고르세요."
        elif not chosen.connected:
            errors[name] = f"{chosen.label}: {NOT_CONNECTED}"
    if draft.source.startswith("mail:") and not settings.AX_MAIL_INBOUND_DOMAIN:
        errors["source"] = "받는 주소 도메인이 설정되지 않았습니다."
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


def issue_address(flow_key: str) -> InboundAddress:
    """받는 주소 `<slug>-<무작위 8자>@<도메인>` 발급(문맥 테넌트). 주소 유일은 DB 제약이 지킨다."""
    tail = "".join(secrets.choice(ADDRESS_CHARS) for _ in range(8))
    address = f"{current_tenant().slug}-{tail}@{settings.AX_MAIL_INBOUND_DOMAIN}"
    return InboundAddress.objects.create(flow=flow_key, address=address)


def active_address(flow_key: str) -> InboundAddress | None:
    return InboundAddress.objects.filter(flow=flow_key, retired_at=None).first()


@transaction.atomic
def save(draft: Draft, editing: FlowDef | None = None) -> FlowDef:
    """검사를 마친 값을 저장. 새 정의는 꺼짐으로, 메일로 받으면 받는 주소가 없을 때 발급."""
    source, _, inlet = draft.source.partition(":")
    target, _, outlet = draft.target.partition(":")
    d = editing or FlowDef(key=draft.key)
    d.name, d.source, d.inlet, d.target, d.outlet, d.ai = (
        draft.name,
        source,
        inlet,
        target,
        outlet,
        draft.ai,
    )
    d.fields = _fields(draft.rows, list(d.fields or []))
    d.updated_at = now()
    d.save()
    if editing is None:
        FlowSettings.objects.create(flow=d.key, enabled=False)
    if source == FlowDef.Source.MAIL and active_address(d.key) is None:
        issue_address(d.key)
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
        "draft": draft,
        "rows": rows,
        "errors": errors,
        "editing": editing,
        "sources": sources(),
        "targets": targets(),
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
        draft = Draft.of(d)
        context = {
            "tenant": tenant,
            "d": d,
            "source": next((c.label for c in sources() if c.value == draft.source), ""),
            "target": next((c.label for c in targets() if c.value == draft.target), ""),
            "settings": FlowSettings.current(d.key),
            "address": active_address(d.key),
            "flows": flow_rows(),
            "saved": request.session.pop(SAVED_KEY, ""),
        }
        return render(request, "intake/ops_def_saved.html", context)
