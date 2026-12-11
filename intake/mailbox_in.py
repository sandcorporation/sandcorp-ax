"""연결 메일함(Outlook) 받기 → 건 (명세 #101 「받기」「건 기준」「반송 먼저」「거름」「중복」).

주기 작업(`intake.jobs.mailbox_poll`, 2분)이 테넌트마다 `poll` 을 부른다. 받기를 `mailbox` 로 고른
켜진 업무마다 그 연결·폴더를 묶어, 연결 하나에 대해:

1. 반송 먼저 — 받은편지함의 배달 실패 보고(키트 `find_dsn`)로 답장을 반송으로 옮긴다. 그 보고 메일은
   고른 폴더에 있어도 거름·건으로 가지 않는다.
2. 고른 폴더마다 키트 `delta`(머리만) → 건 기준(문의 주소가 To·Cc 에) → 중복 → 거름(`triage`,
   메일함 문맥) → 통과한 메일만 본문(`get_message`) → `mail_in.receive_mail`. 다 처리한 뒤
   `ack_delta` — 처리하다 멈추면 다음 조회가 같은 메일을 다시 받고 중복이 막는다.

고르지 않은 폴더는 조회하지 않고, 건 기준을 넘지 못한 메일의 본문은 읽지 않는다. 시작점이 만료되면
키트가 마지막 성공 뒤를 7일(`GAP_DAYS`)까지 메운다 — 그보다 오래 끊겼으면 그 날 수를 남겨 연결
카드가 알린다(`MailboxPoll.gap_days`).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime

from django.utils.html import strip_tags
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.errors import KitError
from sandcorp_kit.mailbox import service
from sandcorp_kit.mailbox.models import MailConnection
from sandcorp_kit.mailbox.provider import MessageHead

from connector import replies
from intake import flows
from intake.mail_in import Via, context, dedupe_key, receive_mail
from intake.mailbox_link import broke_at, days_down
from intake.models import FlowSettings, MailboxPoll, MailHead
from mailgate import inbound
from mailgate.service import InboundMail
from mailgate.triage import address, triage

log = logging.getLogger(__name__)


@dataclass
class Polled:
    """조회 한 번의 수 — 건·걸러냄·건 기준 밖·중복·반송 판정·멈춘 연결."""

    cases: int = 0
    filtered: int = 0
    skipped: int = 0
    duplicate: int = 0
    bounced: int = 0
    failed: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, int]:
        return {
            "cases": self.cases,
            "filtered": self.filtered,
            "skipped": self.skipped,
            "duplicate": self.duplicate,
            "bounced": self.bounced,
            "failed": len(self.failed),
        }


def _targets() -> dict[str, list[FlowSettings]]:
    """연결 id → 그 연결로 받는 켜진 업무 설정(문맥 테넌트)."""
    found: dict[str, list[FlowSettings]] = {}
    rows = FlowSettings.objects.filter(
        enabled=True, mail_route=MailHead.Route.MAILBOX
    ).exclude(mailbox_id="").exclude(mailbox_folder_id="")  # fmt: skip
    for row in rows.order_by("flow"):  # 보낸·임시·정크·지운 편지함은 고를 때 종류로 막았다
        found.setdefault(row.mailbox_id, []).append(row)
    return found


def poll() -> Polled:
    """문맥 테넌트의 메일함 받기 한 번. 연결 하나가 멈춰도(다시 연결·공급자 오류) 나머지는 돈다."""
    done = Polled()
    for connection_id, targets in _targets().items():
        line = MailConnection.objects.filter(
            pk=connection_id, status=MailConnection.Status.CONNECTED
        ).first()  # 다른 테넌트의 연결은 보이지 않는다
        if line is None:
            continue
        try:
            _poll_connection(line, targets, done)
        except KitError as error:
            log.info("메일함 받기 멈춤: 연결 %s %s", line.pk, error.code)
            done.failed.append(line.pk)
    return done


def _state(line: MailConnection) -> MailboxPoll:
    return MailboxPoll.objects.get_or_create(connection_id=line.pk)[0]


def _bounces(line: MailConnection, state: MailboxPoll, done: Polled) -> set[str]:
    """반송 먼저 — 받은편지함의 반송 보고로 답장을 옮기고, 그 보고 메일의 공급자 id 를 돌려준다."""
    since = state.dsn_at or line.connected_at
    reports = service.find_dsn(line, since)
    seen = set(state.dsn_seen)
    fresh = [r for r in reports if r.id not in seen]
    done.bounced += replies.on_dsn(fresh)
    stamps = [r.received_at for r in reports if r.received_at is not None]
    if stamps:
        last = max(stamps)
        state.dsn_seen = [r.id for r in reports if r.received_at == last]
        state.dsn_at = last
        state.save(update_fields=["dsn_at", "dsn_seen"])
    return {r.id for r in reports}


def _poll_connection(line: MailConnection, targets: list[FlowSettings], done: Polled) -> None:
    state = _state(line)
    reports = _bounces(line, state, done)
    for settings in targets:
        _poll_folder(line, settings, state, reports, done)


def _gap(line: MailConnection, folder: str) -> datetime | None:
    entry = (line.cursors or {}).get(folder)
    stamp = entry.get("ok_at") if isinstance(entry, dict) else None
    return datetime.fromisoformat(str(stamp)) if stamp else None


def _poll_folder(
    line: MailConnection,
    settings: FlowSettings,
    state: MailboxPoll,
    reports: set[str],
    done: Polled,
) -> None:
    try:
        flow = flows.find(settings.flow)
    except flows.Unknown:
        return
    folder = settings.mailbox_folder_id
    while True:
        line.refresh_from_db(fields=["cursors"])
        last_ok = _gap(line, folder)
        page = service.delta(line, folder)
        if page.truncated:
            # 끊김 카드와 같은 시작점(끊긴 때)·같은 셈 — 끊긴 줄이 없으면 마지막 받기
            broke = broke_at(line.pk)
            # 마지막 받기 뒤 끊김만 센다 — 다시 연결해 받은 뒤의 옛 기록은 뺀다(#148-38)
            start = broke if broke and (last_ok is None or broke > last_ok) else last_ok
            state.gap_days, state.gap_at = days_down(start, now()), now()
            state.save(update_fields=["gap_days", "gap_at"])
        for head in page.items:
            if head.id in reports:
                continue  # 반송 보고는 위에서 판정했다 — 거름(mailer-daemon)에 가지 않는다
            _one(line, flow, settings, head, done)
        service.ack_delta(line, folder, page.cursor)
        if not page.more:
            return


def _addressed(head: MessageHead, inquiry: str) -> bool:
    """건 기준 — 문의 주소가 To·Cc·`Delivered-To` 에 있다."""
    delivered = (v for k, v in head.headers if k.lower() == "delivered-to")
    return address(inquiry) in {address(a) for a in (*head.to, *head.cc, *delivered)}


def _seen(line: MailConnection, head: MessageHead) -> bool:
    heads = MailHead.objects.filter(connection_id=line.pk, provider_id=head.id)
    if heads.exists():
        return True
    mid = head.message_id.strip().strip("<>").strip()
    return bool(mid) and MailHead.objects.filter(dedupe=dedupe_key(_mail(head))).exists()


def _mail(head: MessageHead, subject: str = "", text: str = "") -> InboundMail:
    """키트 머리 → 받은 메일. 머리(`headers`)는 원문 그대로 — `References`·`Auto-Submitted`·
    우리 답장 표시(`X-AX-Reply`)도 거름·이음에 쓴다. 키트가 64KB 에서 잘랐으면(`headers_truncated`)
    있는 것만. 머리가 비어도 `Message-ID`·`In-Reply-To` 는 키트 칸에서 채운다."""
    headers = list(head.headers)
    names = {k.lower() for k, _ in headers}
    if "message-id" not in names:
        headers.append(("Message-ID", head.message_id))
    if head.in_reply_to and "in-reply-to" not in names:
        headers.append(("In-Reply-To", head.in_reply_to))
    return InboundMail(
        message_id=head.message_id,
        sender=head.sender,
        sender_name=head.sender_name,
        to=(*head.to, *head.cc),
        subject=subject,
        date=head.received_at,
        text=text,
        headers=tuple(headers),
    )


def _one(
    line: MailConnection,
    flow: flows.Flow,
    settings: FlowSettings,
    head: MessageHead,
    done: Polled,
) -> None:
    if settings.mailbox_inquiry_only and not _addressed(head, settings.inquiry_address):
        done.skipped += 1
        return
    if _seen(line, head):
        done.duplicate += 1
        return
    bare = _mail(head)
    verdict = triage(bare, context(settings, bare, own=line.address))
    if verdict.reason is not None:
        inbound.record_filtered(settings.flow, verdict.reason, head.sender)
        done.filtered += 1
        return
    got = service.get_message(line, head.id)  # 건이 될 메일만 본문을 읽는다
    text = got.body if got.body_type == "text" else strip_tags(got.body)
    mail = _mail(got.head, got.subject, text.strip())
    via = Via(line.pk, head.id, head.conversation_id)
    if receive_mail(flow, mail, manual=verdict.kind == "manual", via=via) is None:
        done.duplicate += 1
    else:
        done.cases += 1
