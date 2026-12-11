"""`fake_mail` — 검토 환경 가짜 메일 서비스.

- `fake_mail inbound <종류> --to <받는 주소>`: 서명한 인바운드를 웹훅(`/hooks/mail/`)에 보낸다.
  종류: normal·fwd·auto-reply·spam·loop·forwarding·replay(같은 이벤트 두 번)·bad-signature.
- `fake_mail outbox [--limit N]`: 가짜 서비스가 보낸 메일함.
- `fake_mail delivery bounce|complaint [--to 주소 | --message-id ID] [--soft] [--reason 글]`: 보낸
  메일(기본 가장 최근)의 반송·수신 거부를 서명한 웹훅으로 보낸다. `--soft` 는 일시 반송.
- `fake_mail fail rejected|unavailable|crash [--count N]` · `fake_mail fail clear`: 다음 보내기
  N번을 망가뜨린다 — 받지 않음(곧바로 실패)·닿지 못함(재시도)·보낸 뒤 답 없음(알 수 없음).
- `fake_mail lookup sent|failed|unknown [--to 주소 | --message-id ID]`: 보낸 메일의 조회 결과.
- `fake_mail due [--last-try]`: Outbox 재시도 시각을 지금으로 당기고 끝난 임대를 푼다.
  `--last-try` 는 대기 행을 마지막 시도로 만든다(다음 실패에 dead).

설정이 가짜 서비스를 고르지 않았으면 거절한다.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.db.models import F
from django.test import Client
from django.urls import reverse
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.ext.errors import SlotMisconfigured
from sandcorp_kit.core.models import Outbox

from mailgate.fake import KINDS, FakeMailService, delivery_body, inbound_body, sign
from mailgate.models import FakeFault, FakeSent
from mailgate.service import service


def _fake() -> FakeMailService:
    try:
        svc = service()
    except SlotMisconfigured as e:
        raise CommandError(f"메일 서비스가 없다: {e}") from e
    if not isinstance(svc, FakeMailService):
        raise CommandError("가짜 메일 서비스가 아니다")
    return svc


def _host() -> str:
    return next((h.lstrip(".") for h in settings.ALLOWED_HOSTS if h != "*"), "localhost")


def _sent(options: dict[str, Any]) -> FakeSent:
    rows = FakeSent.objects.order_by("-sent_at", "-pk")
    if options.get("message_id"):
        rows = rows.filter(message_id=options["message_id"])
    elif options.get("to"):
        rows = rows.filter(to__iexact=options["to"])
    found = rows.first()
    if found is None:
        raise CommandError("그런 보낸 메일이 없다")
    return found


def _which(parser: CommandParser) -> None:
    parser.add_argument("--to", default="", help="이 주소로 보낸 가장 최근 메일")
    parser.add_argument("--message-id", default="", help="보낸 메일의 Message-ID(<…> 포함)")


class Command(BaseCommand):
    help = "검토 환경: 가짜 인바운드·반송, 보내기 고장, 조회 결과, Outbox 시각 당기기"

    def add_arguments(self, parser: CommandParser) -> None:
        sub = parser.add_subparsers(dest="action", required=True)
        inbound = sub.add_parser("inbound")
        inbound.add_argument("kind", choices=KINDS)
        inbound.add_argument("--to", required=True)
        inbound.add_argument("--from", dest="sender", default="customer@example.com")
        inbound.add_argument("--subject", default="문의드립니다")
        inbound.add_argument("--text", default="안녕하세요. 주문 건으로 문의드립니다.")
        inbound.add_argument("--via", default="", help="자동 전달한 문의 주소")
        inbound.add_argument("--in-reply-to", default="", help="재답장이 잇는 Message-ID")
        outbox = sub.add_parser("outbox")
        outbox.add_argument("--limit", type=int, default=20)
        delivery = sub.add_parser("delivery")
        delivery.add_argument("kind", choices=("bounce", "complaint"))
        _which(delivery)
        delivery.add_argument("--soft", action="store_true", help="일시 반송(주소를 막지 않음)")
        delivery.add_argument("--reason", default="")
        fail = sub.add_parser("fail")
        fail.add_argument("kind", choices=(*FakeFault.Kind.values, "clear"))
        fail.add_argument("--count", type=int, default=1)
        lookup = sub.add_parser("lookup")
        lookup.add_argument("state", choices=FakeSent.State.values)
        _which(lookup)
        due = sub.add_parser("due")
        due.add_argument("--last-try", action="store_true")

    def handle(self, *args: Any, **options: Any) -> None:
        svc = _fake()
        action = options["action"]
        if action == "delivery":
            self._delivery(svc, options)
            return
        if action == "fail":
            FakeFault.objects.all().delete()
            if options["kind"] != "clear":
                FakeFault.objects.create(kind=options["kind"], remaining=options["count"])
            self.stdout.write(f"fail {options['kind']} ×{options['count']}")
            return
        if action == "lookup":
            sent = _sent(options)
            sent.state = options["state"]
            sent.save(update_fields=["state"])
            self.stdout.write(f"{sent.message_id} {sent.state}")
            return
        if action == "due":
            self._due(options["last_try"])
            return
        if action == "outbox":
            for row in FakeSent.objects.order_by("-sent_at", "-pk")[: options["limit"]]:
                self.stdout.write(
                    f"{row.sent_at:%Y-%m-%d %H:%M} {row.state} {row.message_id} → {row.to}"
                    f" 「{row.subject}」"
                )
            return
        at = now()
        body = inbound_body(
            options["kind"],
            to=options["to"],
            sender=options["sender"],
            subject=options["subject"],
            text=options["text"],
            at=at,
            via=options["via"],
            in_reply_to=options["in_reply_to"],
        )
        secret = "wrong-" + svc.secret if options["kind"] == "bad-signature" else svc.secret
        headers = sign(secret, body, at)
        client = Client(HTTP_HOST=_host())
        times = 2 if options["kind"] == "replay" else 1
        for _ in range(times):
            response = client.post(
                reverse("mail_webhook"), body, content_type="application/json", headers=headers
            )
            self.stdout.write(f"{response.status_code} {response.content.decode()}")

    def _delivery(self, svc: FakeMailService, options: dict[str, Any]) -> None:
        sent = _sent(options)
        at = now()
        body = delivery_body(
            options["kind"],
            message_id=sent.message_id,
            address=sent.to,
            reason=options["reason"],
            permanent=not options["soft"],
        )
        response = Client(HTTP_HOST=_host()).post(
            reverse("mail_webhook"),
            body,
            content_type="application/json",
            headers=sign(svc.secret, body, at),
        )
        self.stdout.write(f"{response.status_code} {response.content.decode()}")

    def _due(self, last_try: bool) -> None:
        at = now()
        pending = Outbox.objects.filter(status=Outbox.Status.PENDING)
        if last_try:
            pending.update(attempts=F("max_attempts") - 1)
        moved = pending.update(due_at=at)
        freed = Outbox.objects.filter(status=Outbox.Status.SENDING).update(
            locked_until=at - timedelta(seconds=1)
        )
        self.stdout.write(f"due pending={moved} lease_expired={freed}")
