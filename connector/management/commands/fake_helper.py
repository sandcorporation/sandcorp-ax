"""`fake_helper <테넌트 slug> <설정.json> [--once]` — 검토 환경 가짜 도우미.

설정은 진짜 도우미와 같은 꼴(workbook, sheets)이다. 운영에서는 `FAKE_HELPER` 가 비어 거절한다.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser
from sandcorp_kit.core.models import Tenant

from axhelper.excel import SheetMap
from axhelper.loop import Helper
from connector.fake_helper import Disabled, LocalServer, XlsxFile


class Command(BaseCommand):
    help = "검토 환경: 일감을 받아 정해진 xlsx 파일에 쓰고 결과를 보고한다"

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("slug")
        parser.add_argument("config")
        parser.add_argument("--once", action="store_true")

    def handle(self, *args: Any, **options: Any) -> None:
        tenant = Tenant.objects.filter(slug=options["slug"]).first()
        if tenant is None:
            raise CommandError("테넌트가 없다")
        try:
            server = LocalServer(tenant)
        except Disabled as e:
            raise CommandError(str(e)) from e
        conf = json.loads(Path(options["config"]).read_text(encoding="utf-8"))
        sheets = {name: SheetMap(**spec) for name, spec in conf["sheets"].items()}
        helper = Helper(server, XlsxFile(conf["workbook"]), sheets)
        if options["once"]:
            helper.send_snapshots()
            self.stdout.write(f"일감 {helper.tick()}")
            return
        helper.run(threading.Event())  # pragma: no cover — 손으로 끄는 루프
