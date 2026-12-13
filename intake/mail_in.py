"""메일 받기 → 건 (명세 #84 「웹훅 순서」의 받는 주소 뒤 단계, 시나리오 3·4·5·10·11·12).

웹훅 갈고리(`AX_MAIL_HOOKS["inbound"]`): 받는 주소 → 테넌트(옛 주소면 걸러낸 줄) → `with_tenant`
→ 같은 메일이면 끝 → 가르기(`mailgate.triage`) → 전달 확인 저장 / 걸러낸 줄 / `receive_mail`.
AI 는 Outbox 일감(`intake.ai.queue`)만 남긴다 — 웹훅 응답은 AI 를 기다리지 않는다.
받기를 연결 메일함(`mail_route=mailbox`)으로 바꾼 업무의 무효가 된 받는 주소로 온 메일은 걸러낸 줄
(「받는 곳 바뀜」)만 남긴다. 연결 메일함 조회(`intake.mailbox_in`)도 `receive_mail` 로 건을 만든다.
"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass
from datetime import timedelta

from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.ops import system_principal

from accounts import tenants
from connector import replies
from intake import ai, flows, services
from intake.config_flow import ConfigFlow
from intake.models import FlowSettings, MailHead, Paste
from mailgate import inbound
from mailgate.service import InboundMail
from mailgate.triage import Context, Reason, address, sender_hash, triage

log = logging.getLogger(__name__)

# 메일로 받은 건의 AI 주체 — 비용은 문맥 테넌트, 원장 actor 는 빈 값(`Paste.pasted_by`).
# kit `system_principal` 의 경로(via)는 cli·migration 뿐이라 cli 로 둔다.
PRINCIPAL = system_principal("intake.mail_in", "cli")
HOUR = timedelta(hours=1)


def _mid(value: str) -> str:
    return value.strip().strip("<>").strip()


def dedupe_key(mail: InboundMail) -> str:
    """중복 키: `Message-ID`, 없으면 (From·Date·제목·본문) 해시. 테넌트는 유일 제약이 더한다."""
    mid = _mid(mail.message_id)
    if mid:
        basis = f"id:{mid}"
    else:
        date = mail.date.isoformat() if mail.date else ""
        basis = "h:" + "\x1f".join((address(mail.sender), date, mail.subject, mail.text))
    return hashlib.sha256(basis.encode()).hexdigest()


def receive(mail: InboundMail) -> None:
    """웹훅 갈고리. 우리 받는 주소가 아니면 버린다(어느 테넌트에도 남기지 않는다)."""
    routed = inbound.route(mail.to)
    if routed is None:
        log.info("우리 받는 주소가 아님 — 버림")
        return
    with with_tenant(routed.tenant):
        if routed.retired:
            inbound.record_filtered(routed.flow, Reason.RETIRED, mail.sender)
            return
        if FlowSettings.current(routed.flow).mail_route == MailHead.Route.MAILBOX:
            inbound.record_filtered(routed.flow, Reason.ROUTE_CHANGED, mail.sender)
            return
        handle(routed.flow, mail)


@dataclass(frozen=True, slots=True)
class Via:
    """연결 메일함으로 받은 메일의 출처 — 키트 연결 id·공급자 메시지 id·스레드(대화) id."""

    connection_id: str
    provider_id: str
    thread_id: str = ""


def context(settings: FlowSettings, mail: InboundMail, *, own: str = "") -> Context:
    """가르기 문맥(문맥 테넌트). `own` 은 연결 메일함 주소 — 주면 메일함 받기 문맥이다."""
    heads = MailHead.objects.all()
    midnight = timezone.localtime(now()).replace(hour=0, minute=0, second=0, microsecond=0)
    return Context(
        inquiry=settings.inquiry_address,
        staff=frozenset(settings.staff_addresses),
        today=heads.filter(received_at__gte=midnight).count(),
        sender_last_hour=heads.filter(
            sender_hash=sender_hash(mail.sender), received_at__gte=now() - HOUR
        ).count(),
        our_message_ids=replies.our_message_ids(mail.message_id),
        enabled=settings.enabled,
        route=MailHead.Route.MAILBOX if own else MailHead.Route.FORWARD,
        own=own,
    )


def handle(flow_key: str, mail: InboundMail) -> Paste | None:
    """문맥 테넌트의 그 업무로 온 메일 한 통. 건을 만들었으면 그 묶음."""
    try:
        flow = flows.find(flow_key)
    except flows.Unknown:
        log.warning("받는 주소의 업무 정의가 없음 — 버림")
        return None
    if MailHead.objects.filter(dedupe=dedupe_key(mail)).exists():
        return None  # 다시 온 같은 메일
    verdict = triage(mail, context(FlowSettings.current(flow_key), mail))
    if verdict.kind == "confirmation":
        inbound.record_confirmation(flow_key, mail)
        return None
    if verdict.reason is not None:
        inbound.record_filtered(flow_key, verdict.reason, mail.sender)
        return None
    return receive_mail(flow, mail, manual=verdict.kind == "manual")


def _previous(mail: InboundMail) -> MailHead | None:
    """고객 재답장이 이은 바로 앞 건 — `In-Reply-To`·`References` 의 받은 메일 가운데 가장 새것."""
    ids = {_mid(mail.header("In-Reply-To"))} | {_mid(r) for r in mail.header("References").split()}
    ids.discard("")
    if not ids:
        return None
    answered = replies.answered_pastes(ids)  # 우리 답장에 단 재답장이면 그 답장의 건
    found = MailHead.objects.filter(Q(message_id__in=ids) | Q(paste_id__in=answered))
    return found.order_by("-received_at", "-id").first()


def receive_mail(
    flow: flows.Flow, mail: InboundMail, *, manual: bool, via: Via | None = None
) -> Paste | None:
    """받은 메일 한 통 → 건 하나(문맥 테넌트). 같은 메일이 이미 있으면 None.

    수동 전달(`manual`)은 고객 칸을 비운다. 보통 문의는 보낸 이로 고객 이름·메일 칸을 채운다.
    `via` 는 연결 메일함으로 받았을 때 그 출처(머리에 경로·연결·공급자 id·스레드 id).
    정지한 테넌트는 건만 만들고 AI·카드는 보낼 함에 붙잡아 둔다(되살리면 돈다).
    """
    sender = address(mail.sender)
    extra: dict[str, object] = {"sender": mail.sender_name or sender, "subject": mail.subject}
    if manual:
        extra["manual"] = True  # 보낸 이는 직원 — 건 제목은 고칠 때 넣은 고객으로(#201)
    elif isinstance(flow, ConfigFlow):
        extra |= flow.sender_fields(mail.sender_name, sender)
    text = f"{mail.subject}\n\n{mail.text}" if mail.subject else mail.text
    try:
        with transaction.atomic():
            paste = services.receive_paste(text, None, flow, source=Paste.Source.MAIL, extra=extra)
            MailHead.objects.create(
                paste=paste,
                dedupe=dedupe_key(mail),
                message_id=_mid(mail.message_id)[:300],
                sender=sender[:320],
                sender_name=mail.sender_name[:200],
                sender_hash=sender_hash(sender),
                to=list(mail.to),
                subject=mail.subject[:998],
                date=mail.date,
                in_reply_to=mail.header("In-Reply-To")[:998],
                references=mail.header("References"),
                manual=manual,
                previous=_previous(mail),
                route=MailHead.Route.MAILBOX if via else MailHead.Route.FORWARD,
                connection_id=via.connection_id if via else "",
                provider_id=via.provider_id[:255] if via else "",
                thread_id=via.thread_id[:255] if via else "",
            )
    except IntegrityError:
        return None  # 같은 메일이 동시에 — 먼저 들어간 건 하나만
    with transaction.atomic():  # 붙잡기 전의 줄을 일꾼이 볼 틈이 없게
        ai.queue(paste, PRINCIPAL)
        if tenants.suspended(paste.tenant):
            tenants.hold_outbox()
    return paste
