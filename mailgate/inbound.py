"""받는 주소 → 테넌트·업무, 다시 발급, 걸러낸 메일 줄 (명세 #84 「웹훅 순서」의 받는 주소 단계).

다시 발급하면 옛 줄에 `retired_at` 을 찍고 새 줄을 만든다(되돌릴 수 없음). 옛 주소로 온 메일은
곧바로 걸러낸 줄(이유 「무효가 된 받는 주소」)만 남긴다. 웹훅 갈고리는 `intake.mail_in.receive`.
"""

from __future__ import annotations

import re
import secrets
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import current_tenant, with_tenant
from sandcorp_kit.core.models import Tenant

from mailgate.models import FilteredMail, ForwardingConfirmation, InboundAddress
from mailgate.service import InboundMail
from mailgate.triage import Reason, address, sender_hash

ADDRESS_CHARS = "abcdefghijklmnopqrstuvwxyz0123456789"
RECENT = timedelta(days=7)
FORWARDING_LINK_HOSTS = frozenset({"mail-settings.google.com"})
"""전달 확인 링크를 링크로 보일 메일 서비스 도메인. 설정 `AX_MAIL_CONFIRM_HOSTS` 가 더한다."""

_CODE = re.compile(r"\d{6,12}")
_URL = re.compile(r"https?://[^\s<>\"']+")


def issue(flow_key: str) -> InboundAddress:
    """받는 주소 `<slug>-<무작위 8자>@<도메인>` 발급(문맥 테넌트). 주소 유일은 DB 제약이 지킨다."""
    tail = "".join(secrets.choice(ADDRESS_CHARS) for _ in range(8))
    addr = f"{current_tenant().slug}-{tail}@{settings.AX_MAIL_INBOUND_DOMAIN}"
    return InboundAddress.objects.create(flow=flow_key, address=addr)


def active(flow_key: str) -> InboundAddress | None:
    return InboundAddress.objects.filter(flow=flow_key, retired_at=None).first()


@transaction.atomic
def reissue(flow_key: str) -> InboundAddress:
    """지금 주소를 무효로 하고 새 주소를 발급한다(문맥 테넌트). 되돌릴 수 없다."""
    InboundAddress.objects.filter(flow=flow_key, retired_at=None).update(retired_at=now())
    return issue(flow_key)


@dataclass(frozen=True, slots=True)
class Routed:
    tenant: Tenant
    flow: str
    retired: bool


def route(to: Iterable[str]) -> Routed | None:
    """받는 이 주소들 가운데 우리 받는 주소(옛 주소 포함). 살아 있는 주소를 먼저 고른다."""
    wanted = {address(a) for a in to}
    rows = list(
        InboundAddress.unscoped(reason="웹훅: 받는 주소로 테넌트 찾기")
        .filter(address__in=wanted)
        .select_related("tenant")
    )
    if not rows:
        return None
    row = min(rows, key=lambda r: r.retired_at is not None)
    return Routed(row.tenant, row.flow, row.retired_at is not None)


def record_filtered(flow_key: str, reason: Reason, sender: str) -> FilteredMail:
    """걸러낸 줄(문맥 테넌트): 시각·이유·보낸 이 해시만."""
    return FilteredMail.objects.create(
        flow=flow_key, reason=reason, sender_hash=sender_hash(sender)
    )


def drop_if_retired(mail: InboundMail) -> bool:
    """무효가 된 받는 주소로 온 메일이면 그 테넌트에 걸러낸 줄을 남기고 True."""
    routed = route(mail.to)
    if routed is None or not routed.retired:
        return False
    with with_tenant(routed.tenant):
        record_filtered(routed.flow, Reason.RETIRED, mail.sender)
    return True


def recent_filtered(flow_key: str) -> list[FilteredMail]:
    """그 업무의 지난 7일 걸러낸 줄(문맥 테넌트, 새것 먼저)."""
    return list(FilteredMail.objects.filter(flow=flow_key, at__gte=now() - RECENT))


def _link_hosts() -> frozenset[str]:
    return FORWARDING_LINK_HOSTS | frozenset(getattr(settings, "AX_MAIL_CONFIRM_HOSTS", ()))


def _host(url: str) -> str:
    return url.split("://", 1)[1].split("/", 1)[0].split("?", 1)[0].lower()


def record_confirmation(flow_key: str, mail: InboundMail) -> ForwardingConfirmation:
    """전달 확인 메일(문맥 테넌트): 확인 코드와 링크만. 링크는 허용 도메인이 아니면 글로 보인다."""
    found = _CODE.search(mail.subject) or _CODE.search(mail.text)
    links = _URL.findall(mail.text)
    allowed = [u for u in links if _host(u) in _link_hosts()]
    link = (allowed or links or [""])[0]
    return ForwardingConfirmation.objects.create(
        flow=flow_key,
        code=found.group(0) if found else "",
        link=link[:2000],
        linked=bool(allowed),
    )


def last_confirmation(flow_key: str) -> ForwardingConfirmation | None:
    """그 업무의 가장 최근 전달 확인 메일(문맥 테넌트)."""
    return ForwardingConfirmation.objects.filter(flow=flow_key).first()
