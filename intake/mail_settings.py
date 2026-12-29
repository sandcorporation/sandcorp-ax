"""흐름 설정의 메일 업무 칸 문맥(업무마다 하나): 켜기, 받는 주소, 경로, 메일 연결·폴더·필터,
문의·직원 주소, 걸러낸 메일, 답장. 경로는 업무 정의가 허용한 길만 보인다.

POST 동작은 `intake.flow_settings.ACTIONS` 에 있다. 폼마다 `flow`(업무 키)를 싣는다.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime
from functools import cached_property

from django.conf import settings as conf
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.http import Http404
from sandcorp_kit.core.context import current_tenant
from sandcorp_kit.mailbox.models import MailConnection

from intake import mailbox_link
from intake.mailbox_link import Connection, Folder, Folders
from intake.models import FlowDef, FlowSettings, MailHead
from mailgate import inbound
from mailgate import service as mail
from mailgate.models import FilteredMail, ForwardingConfirmation, InboundAddress
from mailgate.triage import DAILY_LIMIT, Reason

KEEP_DAYS = 90
NEED_INQUIRY = "켜려면 문의 주소가 있어야 합니다."
BAD_ADDRESS = "메일 주소 꼴이 아닙니다."
_SPLIT = re.compile(r"[\s,;]+")
FORWARD_HINT = "Gmail·Outlook 등 문의 메일함 설정에서 이 주소로 자동 전달을 걸어야 받습니다"
NOT_FORWARDED = "아직 전달된 메일이 없습니다"
NO_CONNECTION = "메일 연결이 없습니다"
GMAIL_SEND_ONLY = "Gmail 연결은 보내기만 됩니다"


@dataclass(frozen=True, slots=True)
class FilteredRow:
    at: object
    reason: str
    sender: str  # 해시 앞뒤 몇 자


@dataclass(frozen=True, slots=True)
class RouteChoice:
    value: str
    label: str
    hint: str = ""  # 이 길이 무엇을 뜻하나(`ROUTE_HINTS`)


REPLY_TO_HINT = "고객이 답장하면 문의 주소로 와서 새 건으로 이어집니다"
"""답장의 Reply-To 뜻 — 보내는 길이 무엇이든 같다(#195). 길 뜻 줄(`ROUTE_HINTS`)도 이 말을 쓴다."""
ROUTE_HINTS = {
    "forward": "문의 메일함의 자동 전달로 받습니다",
    "mailbox": "연결한 메일함의 폴더에서 바로 가져옵니다",
    "ours": f"서비스 발송 주소에서 나갑니다 · {REPLY_TO_HINT}",
    "customer": f"연결한 메일 계정에서 나갑니다 · {REPLY_TO_HINT}",
}
MAILBOX_ROUTES = frozenset({"mailbox", "customer"})
"""메일 연결(키트 `mailbox`)로만 쓰는 길 — 받기 `mailbox`·보내기 `customer`."""


@dataclass(frozen=True, slots=True)
class InletView:
    """연결 하나를 골랐을 때의 폴더 칸 — 연결 칸을 바꾸면 스크립트가 이것으로 바로 다시 그린다."""

    scope: str  # 연결 칸 설명(범위)
    needs_read: bool  # [받기 권한 더하기]
    folders: Folders
    empty: str  # 후보가 없을 때 칸 글
    hint: str
    block: str = ""  # 이 연결로는 받기 경로 「연결 메일함」을 고를 수 없는 까닭(`receive_block`)

    def data(self) -> dict[str, object]:
        return asdict(self) | {
            "folders": [[f.id, f.name] for f in self.folders],
            "truncated": self.folders.truncated,
        }


FOLDER_HINT = "보낸·임시·정크·지운 편지함은 고를 수 없습니다"
BROKEN_HINT = "받기 멈춤 · 다시 연결하면 이 폴더에서 다시 받습니다"


def inlet_view(saved: FlowSettings, c: Connection | None) -> InletView:
    scope = ("보내기 · 받기" if c.can_read else "보내기") if c else ""
    if c is None:
        return InletView(scope, False, Folders(), "연결을 먼저 고르세요", FOLDER_HINT)
    if c.state != "connected":
        found = folder_choices(saved, c)
        return InletView(
            scope, False, found, "다시 연결한 뒤 고를 수 있습니다",
            BROKEN_HINT if found else FOLDER_HINT,
        )  # fmt: skip
    if c.provider != "microsoft":
        return InletView(scope, False, Folders(), GMAIL_SEND_ONLY, FOLDER_HINT)
    if not c.can_read:
        return InletView(scope, True, Folders(), "", FOLDER_HINT)
    return InletView(scope, False, mailbox_link.folders(c.id), "연결을 먼저 고르세요", FOLDER_HINT)


def route_block(route: str, c: Connection | None, connections: list[Connection]) -> str:
    """그 연결(골라 두지 않음은 None)로는 메일 길 `route` 를 고를 수 없는 까닭 — 받기·보내기
    라디오의 꺼짐·까닭 글은 모두 이 한 규칙에서 나온다(#188·#191). 메일 연결이 없으면 메일함 길은
    다 꺼지고, Gmail 연결은 보내기만 된다."""
    if route not in MAILBOX_ROUTES:
        return ""
    if not connections:
        return NO_CONNECTION
    return GMAIL_SEND_ONLY if route == "mailbox" and c and c.provider == "google" else ""


def receive_block(c: Connection | None, connections: list[Connection]) -> str:
    """받기 `mailbox` 의 까닭(`route_block`) — 서버(첫 화면)와 스크립트(연결 칸 바꿀 때)가 쓴다."""
    return route_block("mailbox", c, connections)


# 메일 칸 폼 이름을 화면에 그리는 순서로(오류 초점은 이 중 첫 칸).
FIELD_ORDER = ("mail_route", "reply_route", "mailbox", "folder", "inquiry", "staff")


@dataclass
class MailPanel:
    d: FlowDef
    settings: FlowSettings
    address: InboundAddress | None
    filtered: list[FilteredRow]
    inquiry: str
    staff: str  # 줄마다 주소 하나
    confirmation: ForwardingConfirmation | None = None
    mail_route: str = ""
    reply_route: str = ""
    mailbox_id: str = ""
    folder_id: str = ""
    inquiry_only: bool = True
    connections: list[Connection] = field(default_factory=list)
    stale_forward: int = 0  # 무효가 된 받는 주소로 온 메일 수(7일)
    forwarded_at: datetime | None = None  # 지금 받는 주소로 전달이 마지막으로 온 때(`last_forward`)
    errors: dict[str, str] = field(default_factory=dict)
    notice: object = None  # 공급자에서 돌아온 결과(`mailbox_page.Notice`)
    focus_folder: bool = False

    forward_hint = FORWARD_HINT
    not_forwarded = NOT_FORWARDED

    @property
    def error_focus(self) -> str:
        """저장·켜기를 못 했을 때 초점이 갈 칸 — 오류가 있는 첫 칸(화면 순서, 폼 이름)."""
        return next((k for k in FIELD_ORDER if k in self.errors), "")

    @property
    def focus_route(self) -> str:
        """경로 칸 오류면 초점이 갈 라디오 값 — 고른 길, 없으면 첫 길."""
        name = self.error_focus
        choices = {"mail_route": self.inlets, "reply_route": self.outlets}.get(name, [])
        values = [c.value for c in choices]
        chosen = self.mail_route if name == "mail_route" else self.reply_route
        return chosen if chosen in values else (values[0] if values else "")

    @property
    def focus_switch(self) -> str:
        """켜기·끄기 뒤 알림의 `focus` — 같은 업무 칸의 켜기·끄기 단추로."""
        return focus_of("mail_switch", self.d.key)

    @property
    def focus_save(self) -> str:
        return focus_of("mail_save", self.d.key)

    @property
    def focus_reissue(self) -> str:
        return focus_of("mail_reissue", self.d.key)

    @property
    def chosen(self) -> Connection | None:
        return next((c for c in self.connections if c.id == self.mailbox_id), None)

    @property
    def offers_mailbox(self) -> bool:
        """허용 경로에 메일 연결(받기 `mailbox`·보내기 `customer`)이 있나."""
        return "mailbox" in self.d.inlets or any(c.value == "customer" for c in self.outlets)

    @property
    def offers_inlet(self) -> bool:
        """받기 경로에 연결 메일함이 있나 — 있으면 폴더 칸을 늘 그린다(경로를 고른 자리에서 바로
        쓰게, 스크립트는 다른 경로일 때 숨기기만 한다)."""
        return "mailbox" in self.d.inlets

    @property
    def uses_mailbox(self) -> bool:
        return self.mail_route == "mailbox" or self.reply_route == "customer"

    @property
    def inlet_block(self) -> str:
        """받기 `mailbox` 를 고를 수 없는 까닭(이미 골라 둔 것은 막지 않는다)."""
        return "" if self.mail_route == "mailbox" else self.inlet.block

    @property
    def outlet_block(self) -> str:
        """보내기 `customer` 를 고를 수 없는 까닭(이미 골라 둔 것은 막지 않는다)."""
        if self.reply_route == "customer":
            return ""
        return route_block("customer", self.chosen, self.connections)

    @property
    def needs_connection(self) -> bool:
        """허용된 메일함 길이 메일 연결이 없어 꺼졌나 — 「메일 연결」로 가는 링크를 단다."""
        blocks = [self.inlet_block for c in self.inlets if c.value == "mailbox"]
        blocks += [self.outlet_block for c in self.outlets if c.value == "customer"]
        return NO_CONNECTION in blocks

    @cached_property
    def inlet_views(self) -> dict[str, InletView]:
        """연결마다 폴더 칸(골라 두지 않음은 `""`). 저장 오류 뒤 연결만 바꿔도 그 연결의 폴더 후보·
        범위가 바로 보이게 화면에 모두 싣는다(#168)."""
        if not self.offers_inlet:
            return {}
        views = {c.id: self._view(c) for c in self.connections}
        return {"": self._view(None)} | views

    def _view(self, c: Connection | None) -> InletView:
        return replace(inlet_view(self.settings, c), block=receive_block(c, self.connections))

    @property
    def inlet(self) -> InletView:
        """고른 연결의 폴더 칸."""
        c = self.chosen
        return self.inlet_views.get(c.id if c else "") or self._view(c)

    @property
    def inlet_data(self) -> dict[str, dict[str, object]]:
        return {k: v.data() for k, v in self.inlet_views.items()}

    @property
    def needs_read(self) -> bool:
        """받기 `mailbox` 를 고른 Outlook 연결이 보내기만 허락받았나 — [받기 권한 더하기]."""
        return self.inlet.needs_read

    @property
    def broken(self) -> bool:
        """고른 연결이 끊겨 다시 연결해야 하나 — 폴더 목록을 못 읽어 저장한 폴더만 보인다."""
        c = self.chosen
        return bool(c and c.state != "connected")

    @property
    def folders(self) -> Folders:
        return self.inlet.folders

    @property
    def sent_account(self) -> str:
        """답장의 보낸 계정."""
        return _sender(self.reply_route, self.chosen)

    @property
    def inlets(self) -> list[RouteChoice]:
        """업무 정의가 허용한 받기 경로."""
        return allowed(self.d)[0]

    @property
    def outlets(self) -> list[RouteChoice]:
        """업무 정의가 허용한 보내기 경로(메일로 답하는 업무만)."""
        return allowed(self.d)[1]

    @property
    def reply(self) -> list[tuple[str, str, bool, str]]:
        """「답장」 보기 전용 (라벨, 값, 고정폭, 뜻 한 줄).

        Reply-To 의 뜻 한 줄은 보낸 계정과 왜 다른지(#195)."""
        return [
            ("보낸 이 이름", current_tenant().name, False, ""),
            ("보낸 계정", self.sent_account, True, ""),
            ("답장 받는 주소", self.settings.inquiry_address or "—", True, REPLY_TO_HINT),
            ("하루 상한", f"{DAILY_LIMIT}통", False, ""),
            ("본문 보관", f"{KEEP_DAYS}일", False, ""),
        ]


def last_forward(flow_key: str, address: InboundAddress | None) -> datetime | None:
    """지금 받는 주소로 전달이 걸렸다는 증거 — 그 주소를 발급한 뒤 받은 전달 확인 메일·건이 된
    전달 메일·걸러낸 메일(무효가 된 받는 주소로 온 것 빼고) 가운데 마지막 때. 없으면 None(#190)."""
    if address is None:
        return None
    since = address.issued_at
    found = [
        ForwardingConfirmation.objects.filter(flow=flow_key, at__gte=since)
        .values_list("at", flat=True)
        .first(),
        MailHead.objects.filter(
            paste__flow=flow_key, route=MailHead.Route.FORWARD, received_at__gte=since
        )
        .order_by("-received_at")
        .values_list("received_at", flat=True)
        .first(),
        FilteredMail.objects.filter(flow=flow_key, at__gte=since)
        .exclude(reason=Reason.ROUTE_CHANGED)
        .values_list("at", flat=True)
        .first(),
    ]
    return max((t for t in found if t is not None), default=None)


def not_forwarded(flow_key: str, settings: FlowSettings) -> bool:
    """자동 전달로 받는데 지금 받는 주소로 아직 아무것도 오지 않았나 — 켜기 알림에 함께 말한다."""
    if settings.mail_route == "mailbox":
        return False
    return last_forward(flow_key, inbound.active(flow_key)) is None


def focus_of(action: str, key: str) -> str:
    """메일 칸 동작 뒤 초점 자리 이름(`accounts.notices.notify` 의 `focus`)."""
    return f"{action}:{key}"


def _label(reason: str) -> str:
    try:
        return Reason(reason).label
    except ValueError:
        return reason


def _short(digest: str) -> str:
    return f"{digest[:4]}…{digest[-3:]}" if len(digest) > 8 else digest


def _rows(found: list[FilteredMail]) -> list[FilteredRow]:
    return [FilteredRow(f.at, _label(f.reason), _short(f.sender_hash)) for f in found]


def allowed(d: FlowDef) -> tuple[list[RouteChoice], list[RouteChoice]]:
    """(허용 받기 경로, 허용 보내기 경로). 보내기는 메일로 답하는 업무만."""
    ins = [RouteChoice(k, mail.INLET_LABELS.get(k, k), ROUTE_HINTS.get(k, "")) for k in d.inlets]
    outs = (
        [RouteChoice(k, mail.OUTLET_LABELS.get(k, k), ROUTE_HINTS.get(k, "")) for k in d.outlets]
        if d.target == FlowDef.Target.MAIL_REPLY
        else []
    )
    return ins, outs


def check_routes(d: FlowDef, mail_route: str, reply_route: str) -> dict[str, str]:
    """고른 경로가 업무 정의가 허용한 것인지. 칸 오류(폼 이름 → 말)."""
    ins, outs = allowed(d)
    errors = {}
    if ins and mail_route not in {c.value for c in ins}:
        errors["mail_route"] = "받기 경로를 고르세요."
    if outs and reply_route not in {c.value for c in outs}:
        errors["reply_route"] = "보내기 경로를 고르세요."
    return errors


def folder_choices(saved: FlowSettings, c: Connection) -> Folders:
    """받을 폴더 후보. 연결이 끊겨 목록을 못 읽으면 그 연결로 저장해 둔 폴더 하나 — 다시 연결하면
    그 폴더에서 다시 받으니 설정을 잃은 것이 아니다."""
    if c.state == "connected":
        return mailbox_link.folders(c.id)
    if saved.mailbox_id == c.id and saved.mailbox_folder_id:
        return Folders([Folder(saved.mailbox_folder_id, saved.mailbox_folder_name)])
    return Folders()


def check_mailbox(
    flow_key: str, mail_route: str, reply_route: str, mailbox_id: str, folder_id: str
) -> tuple[dict[str, str], Folder | None]:
    """메일 연결·폴더 칸 오류와 고른 폴더. 메일 연결 길을 안 쓰면 검사하지 않는다."""
    if mail_route != "mailbox" and reply_route != "customer":
        return {}, None
    c = mailbox_link.find(mailbox_id)
    if c is None:
        return {"mailbox": "메일 연결을 고르세요."}, None
    if mail_route != "mailbox":
        return {}, None
    if c.provider == "google":
        return {"mail_route": "Gmail 연결은 받는 곳으로 고를 수 없습니다. 보내기만 됩니다."}, None
    if not c.can_read:
        return {"mail_route": "받기 권한을 더해야 합니다."}, None
    choices = folder_choices(FlowSettings.current(flow_key), c)
    folder = next((f for f in choices if f.id == folder_id), None)
    if folder is None:
        return {"folder": "폴더를 고르세요."}, None
    same = FlowSettings.objects.filter(mailbox_id=c.id, mailbox_folder_id=folder.id)
    taken = same.filter(mail_route="mailbox").exclude(flow=flow_key).first()
    if taken:
        other = FlowDef.objects.filter(key=taken.flow).values_list("name", flat=True).first()
        return {"folder": f"다른 업무가 쓰고 있습니다 ({other or taken.flow})."}, None
    return {}, folder


def _sender(reply_route: str, c: Connection | None) -> str:
    if reply_route == "customer":
        return f"{c.address} · {c.label}" if c else "—"
    return conf.AX_MAIL_FROM or "—"


def reply_sender(route: str, account: str, connection_id: str) -> str:
    """답장 한 판을 보낸 계정 — 판에 적힌 길·계정(`ReplyMail`). 연결이면 「주소 · Outlook」."""
    if route != "customer":
        return conf.AX_MAIL_FROM or "—"
    line = MailConnection.objects.filter(pk=connection_id).first() if connection_id else None
    label = next(
        (v for k, v in mailbox_link.PROVIDER_LABELS.items() if line and k == line.provider), ""
    )
    return " · ".join(filter(None, (account or "—", label)))


def mail_flow(key: str) -> tuple[FlowDef, FlowSettings]:
    """문맥 테넌트의 메일로 받는 DB 업무. 없으면(다른 테넌트 키 포함) 404."""
    d = FlowDef.objects.filter(key=key, source=FlowDef.Source.MAIL).first() if key else None
    if d is None:
        raise Http404
    return d, FlowSettings.current(d.key)


def _default(route: str, choices: list[RouteChoice]) -> str:
    """아직 안 골랐으면(또는 허용에서 빠졌으면) 허용된 첫 길을 골라 둔다."""
    values = [c.value for c in choices]
    return route if route in values else (values[0] if values else "")


def _preselect(connections: list[Connection]) -> str:
    """아직 연결을 안 골랐을 때 골라 둘 연결 — 연결된 것 가운데 받기 경로로 쓸 수 있는 Outlook
    (받기 권한이 있으면 먼저, 없어도 그 자리에서 [받기 권한 더하기]), 없으면 연결된 것, 없으면
    첫 것. 폴더 칸이 고른 자리에서 바로 차도록. 그 연결을 쓰는 경로로 저장할 때만 설정에 남는다
    (#188)."""
    order = sorted(
        connections,
        key=lambda c: (c.state != "connected", c.provider != "microsoft", not c.can_read),
    )
    return order[0].id if order else ""


def panel(d: FlowDef, settings: FlowSettings, draft: Mapping[str, str] | None = None) -> MailPanel:
    inquiry = settings.inquiry_address
    staff = "\n".join(settings.staff_addresses)
    ins, outs = allowed(d)
    routes = _default(settings.mail_route, ins), _default(settings.reply_route, outs)
    connections = mailbox_link.connections()
    mailbox_id = settings.mailbox_id or _preselect(connections)
    folder_id = settings.mailbox_folder_id
    only = settings.mailbox_inquiry_only
    if draft is not None:
        inquiry, staff = draft.get("inquiry", ""), draft.get("staff", "")
        routes = draft.get("mail_route", routes[0]), draft.get("reply_route", routes[1])
        # 폴더 칸이 꺼져(목록 없음) 안 실려 왔으면 저장된 폴더를 그대로 둔다
        mailbox_id, folder_id = draft.get("mailbox", ""), draft.get("folder", folder_id)
        only = "inquiry_only" in draft
    filtered = inbound.recent_filtered(d.key)
    address = inbound.active(d.key)
    return MailPanel(
        d,
        settings,
        address,
        _rows(filtered),
        inquiry,
        staff,
        inbound.last_confirmation(d.key),
        *routes,
        mailbox_id,
        folder_id,
        only,
        connections=connections,
        stale_forward=sum(f.reason == Reason.ROUTE_CHANGED for f in filtered),
        forwarded_at=last_forward(d.key, address),
    )


def panels(draft_for: str = "", draft: Mapping[str, str] | None = None) -> list[MailPanel]:
    """메일로 받는 업무마다 칸 하나. `draft_for` 업무 칸은 저장 못 한 값(`draft`)으로."""
    return [
        panel(d, FlowSettings.current(d.key), draft if d.key == draft_for else None)
        for d in FlowDef.objects.filter(source=FlowDef.Source.MAIL)
    ]


def _valid(addr: str) -> bool:
    try:
        validate_email(addr)
    except ValidationError:
        return False
    return True


def check_addresses(inquiry: str, staff: str) -> tuple[str, list[str], dict[str, str]]:
    """(문의 주소, 직원 주소 목록, 칸 오류). 주소는 소문자, 직원 주소는 겹침을 뺀다."""
    errors: dict[str, str] = {}
    inquiry = inquiry.strip().lower()
    if inquiry and not _valid(inquiry):
        errors["inquiry"] = BAD_ADDRESS
    found = list(dict.fromkeys(a.lower() for a in _SPLIT.split(staff) if a))
    bad = [a for a in found if not _valid(a)]
    if bad:
        errors["staff"] = f"{BAD_ADDRESS} {', '.join(bad)}"
    return inquiry, found, errors
