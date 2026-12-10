"""`mailbox_poll --tenant <slug>` — 연결 메일함 받기 한 번(주기 작업 `intake.mailbox_poll` 과 같다).

키트 `kit_mailbox poll` 은 머리만 읽는다. 이 명령은 반송 판정·건 기준·거름·건 만들기까지 한다.
"""

from __future__ import annotations

from argparse import ArgumentParser

from django.core.management.base import BaseCommand, CommandError
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Tenant

from intake import mailbox_in


class Command(BaseCommand):
    help = "연결 메일함 받기 한 번: 반송 판정 → 건 기준 → 거름 → 건"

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
