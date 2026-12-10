"""흐름 설정의 메일 업무 칸 문맥(업무마다 하나): 켜기, 받는 주소, 문의·직원 주소, 걸러낸 메일, 답장.

POST 동작은 `intake.flow_settings.ACTIONS` 에 있다. 폼마다 `flow`(업무 키)를 싣는다.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field

from django.conf import settings as conf
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.http import Http404
from sandcorp_kit.core.context import current_tenant

from intake.models import FlowDef, FlowSettings
from mailgate import inbound
from mailgate.models import FilteredMail, ForwardingConfirmation, InboundAddress
from mailgate.triage import DAILY_LIMIT, Reason

KEEP_DAYS = 90
NEED_INQUIRY = "켜려면 문의 주소가 있어야 합니다."
BAD_ADDRESS = "메일 주소 꼴이 아닙니다."
_SPLIT = re.compile(r"[\s,;]+")


@dataclass(frozen=True, slots=True)
class FilteredRow:
    at: object
    reason: str
    sender: str  # 해시 앞뒤 몇 자


@dataclass
class MailPanel:
    d: FlowDef
    settings: FlowSettings
    address: InboundAddress | None
    filtered: list[FilteredRow]
    inquiry: str
    staff: str  # 줄마다 주소 하나
    confirmation: ForwardingConfirmation | None = None
    errors: dict[str, str] = field(default_factory=dict)

    @property
    def reply(self) -> list[tuple[str, str, bool]]:
        """「답장」 보기 전용 (라벨, 값, 고정폭)."""
        return [
            ("보낸 이 이름", current_tenant().name, False),
            ("보내는 주소", conf.AX_MAIL_FROM or "—", True),
            ("Reply-To", self.settings.inquiry_address or "—", True),
            ("하루 상한", f"{DAILY_LIMIT}통", False),
            ("본문 보관", f"{KEEP_DAYS}일", False),
        ]


def _label(reason: str) -> str:
    try:
        return Reason(reason).label
    except ValueError:
        return reason


def _short(digest: str) -> str:
    return f"{digest[:4]}…{digest[-3:]}" if len(digest) > 8 else digest


def _rows(found: list[FilteredMail]) -> list[FilteredRow]:
    return [FilteredRow(f.at, _label(f.reason), _short(f.sender_hash)) for f in found]


def mail_flow(key: str) -> tuple[FlowDef, FlowSettings]:
    """문맥 테넌트의 메일로 받는 DB 업무. 없으면(다른 테넌트 키 포함) 404."""
    d = FlowDef.objects.filter(key=key, source=FlowDef.Source.MAIL).first() if key else None
    if d is None:
        raise Http404
    return d, FlowSettings.current(d.key)


def panel(d: FlowDef, settings: FlowSettings, draft: Mapping[str, str] | None = None) -> MailPanel:
    inquiry = settings.inquiry_address
    staff = "\n".join(settings.staff_addresses)
    if draft is not None:
        inquiry, staff = draft.get("inquiry", ""), draft.get("staff", "")
    return MailPanel(
        d,
        settings,
        inbound.active(d.key),
        _rows(inbound.recent_filtered(d.key)),
        inquiry,
        staff,
        inbound.last_confirmation(d.key),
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
