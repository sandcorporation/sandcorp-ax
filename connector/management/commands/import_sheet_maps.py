"""`manage.py import_sheet_maps <테넌트 slug> <도우미 설정.json>`: `sheets` 를 맞춤으로 옮긴다.

맞춤이 있는 종류는 손대지 않아 몇 번 돌려도 같다. 확인된 맞춤이 없는 종류의 사본은 받지 않는다.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Tenant

from axhelper.excel import SheetMap
from connector import mapping


class Command(BaseCommand):
    help = "도우미 설정의 sheets 를 장부 맞춤(출처 「이전」, 확인됨)으로 옮긴다"

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("slug")
        parser.add_argument("config")

    def handle(self, *args: Any, **options: Any) -> None:  # Any: Django 명령 서명
        tenant = Tenant.objects.filter(slug=options["slug"]).first()
        if tenant is None:
            raise CommandError("없는 테넌트")
        try:
            conf = json.loads(Path(options["config"]).read_text(encoding="utf-8"))
            sheets = {kind: SheetMap(**spec) for kind, spec in conf["sheets"].items()}
            with with_tenant(tenant):
                done = mapping.import_sheets(sheets)
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
            raise CommandError(f"설정을 옮기지 못했다: {e}") from e
        for label, names in (
            ("옮김", done.added),
            ("그대로 둠", done.kept),
            ("모형에 없는 칸", done.ignored),
        ):
            if names:
                self.stdout.write(f"{label}: {', '.join(names)}")
