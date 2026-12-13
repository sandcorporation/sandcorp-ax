"""`manage.py load_reference <테넌트 slug> <자료.json>` — 테넌트 기준 자료를 통째로 바꾼다."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Tenant

from accounts.tenants import is_demo
from orders import reference


class Command(BaseCommand):
    help = "테넌트 기준 자료(거래처·품목·애매한 말)를 JSON 에서 통째로 바꾼다."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("slug")
        parser.add_argument("path", type=Path)

    def handle(self, *args: Any, slug: str, path: Path, **options: Any) -> None:
        tenant = Tenant.objects.filter(slug=slug).first()
        if tenant is None:
            raise CommandError(f"테넌트 없음: {slug}")
        data = json.loads(path.read_text(encoding="utf-8"))
        if "words" in data and not is_demo(tenant):  # 쌓인 말을 통째로 바꾼다
            raise CommandError(f"`words` 칸이 있는 자료는 시연 테넌트에만 넣는다: {slug}")
        with with_tenant(tenant):
            ref = reference.replace(data)
        self.stdout.write(
            f"{slug}: 거래처 {len(ref.customers)} · 품목 {len(ref.products)}"
            f" · 애매한 말 {len(ref.vague)}"
        )
