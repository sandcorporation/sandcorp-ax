"""`fake_mail` — 검토 환경 가짜 메일 서비스.

- `fake_mail inbound <종류> --to <받는 주소>`: 서명한 인바운드를 웹훅(`/hooks/mail/`)에 보낸다.
  종류: normal·fwd·auto-reply·spam·loop·forwarding·replay(같은 이벤트 두 번)·bad-signature.
- `fake_mail outbox [--limit N]`: 가짜 서비스가 보낸 메일함.

설정이 가짜 서비스를 고르지 않았으면 거절한다.
"""

from __future__ import annotations

from typing import Any

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.test import Client
from django.urls import reverse
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.ext.errors import SlotMisconfigured

from mailgate.fake import KINDS, FakeMailService, inbound_body, sign
from mailgate.models import FakeSent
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


class Command(BaseCommand):
    help = "검토 환경: 서명한 가짜 인바운드 보내기·가짜 보낸 메일함 보기"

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

    def handle(self, *args: Any, **options: Any) -> None:
        svc = _fake()
        if options["action"] == "outbox":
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
