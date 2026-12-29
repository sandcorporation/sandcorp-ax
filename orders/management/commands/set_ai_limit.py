"""`manage.py set_ai_limit <slug> <USD> <까닭>` — 테넌트의 월 AI 비용 한도(`ai.monthly.cost`)."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser
from sandcorp_kit.ai.usage import MONTHLY_COST_RULE
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.core.ops import system_principal, trusted_entry
from sandcorp_kit.usage.limits import set_limit

from accounts import money


class Command(BaseCommand):
    help = "테넌트의 월 AI 비용 한도(USD)를 바꾼다."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("slug")
        parser.add_argument("usd")
        parser.add_argument("reason")

    def handle(self, *args: Any, slug: str, usd: str, reason: str, **options: Any) -> None:
        tenant = Tenant.objects.filter(slug=slug).first()
        if tenant is None:
            raise CommandError(f"테넌트 없음: {slug}")
        try:
            micro = int(Decimal(usd) * 1_000_000)
        except InvalidOperation as error:
            raise CommandError(f"금액이 아니다: {usd}") from error
        with with_tenant(tenant):
            row = set_limit(
                system_principal("set_ai_limit", "cli"),
                MONTHLY_COST_RULE,
                limit=micro,
                reason=reason,
                entry=trusted_entry("cli"),
            )
        self.stdout.write(f"{slug}: 월 AI 한도 {money.usd(Decimal(row.limit) / 1_000_000)}")
