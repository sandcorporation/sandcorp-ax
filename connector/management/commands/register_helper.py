"""`manage.py register_helper <테넌트 slug> <client_id>` — 도우미 기계 자격을 테넌트 하나에 배정.

끄기는 키트 명령(`kit_clients federated disable …`)으로 한다 — 다음 요청부터 401.
"""

from __future__ import annotations

from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.core.ops import system_principal

from connector import clients


class Command(BaseCommand):
    help = "도우미 기계 자격을 테넌트 하나에 배정한다"

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("slug")
        parser.add_argument("client_id")

    def handle(self, *args: Any, **options: Any) -> None:
        tenant = Tenant.objects.filter(slug=options["slug"]).first()
        if tenant is None:
            raise CommandError("없는 테넌트")
        try:
            info = clients.register(
                tenant, options["client_id"], principal=system_principal("register_helper", "cli")
            )
        except clients.OtherTenant as e:
            raise CommandError(str(e)) from e
        self.stdout.write(f"{info.client_id} → {tenant.slug}")
