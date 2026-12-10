"""`mailbox_poll --tenant <slug>` — 연결 메일함 받기 한 번(주기 작업 `intake.mailbox_poll` 과 같다).

키트 `kit_mailbox poll` 은 머리만 읽는다. 이 명령은 반송 판정·건 기준·거름·건 만들기까지 한다.
검토 환경 순서는 `--help` 끝(`REVIEW`)에 있다.
"""

from __future__ import annotations

from argparse import ArgumentParser, RawDescriptionHelpFormatter
from typing import Any

from django.core.management.base import BaseCommand, CommandError
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Tenant

from intake import mailbox_in

REVIEW = """검토 환경(가짜 메일함 서버, 녹화본은 키트 패키지 안 — --recorded 없이):
  kit_mailbox fake-server --port 8765
  kit_mailbox fake-put help --folder AAMk-ask --folder-name 문의 --parent <받은편지함 id> \\
      --from kim@example.com --sender-name 김고객 \\
      --to help@example.com --header Delivered-To:help@example.com \\
      --header References:<a@example.com>
  mailbox_poll --tenant <slug>

  fake-put 폴더: --folder-name(표시 이름) --parent(부모 폴더 id, 하위 폴더) --folder-kind
  (inbox·sentitems·drafts·junkemail·deleteditems·archive — 받는 곳 거름은 이것으로).
  머리: --sender-name(보낸 이 표시 이름) --header 이름:값(여러 번, Delivered-To·References·
  Auto-Submitted·X-AX-Reply 등)."""


class Command(BaseCommand):
    help = "연결 메일함 받기 한 번: 반송 판정 → 건 기준 → 거름 → 건"

    def create_parser(self, prog_name: str, subcommand: str, **kwargs: Any) -> Any:
        parser = super().create_parser(prog_name, subcommand, epilog=REVIEW, **kwargs)
        parser.formatter_class = RawDescriptionHelpFormatter
        return parser

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument("--tenant", required=True, help="테넌트 slug")

    def handle(self, *args: object, **options: object) -> None:
        tenant = Tenant.objects.filter(slug=str(options["tenant"])).first()
        if tenant is None:
            raise CommandError(f"없는 테넌트: {options['tenant']}")
        with with_tenant(tenant):
            done = mailbox_in.poll()
        counts = " ".join(f"{k}={v}" for k, v in done.as_dict().items())
        self.stdout.write(counts)
