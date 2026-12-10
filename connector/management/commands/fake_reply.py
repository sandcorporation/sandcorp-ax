"""`fake_reply` — 검토 환경: 답장 시각 당기기(가짜 메일 서비스일 때만).

- `fake_reply age [--hours 24]`: 알 수 없는 답장이 그만큼 전에 알 수 없음에 들고, 그때 마지막으로
  조회한 것으로 당긴다 — 다음 주기 lookup(`kit_jobs run connector.look_unknown`)이 묻고,
  24시간이면 관리자 단추가 열린다.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from django.core.management.base import BaseCommand, CommandParser
from sandcorp_kit.core.clock import now

from connector.models import ReplyMail, Write
from mailgate.management.commands.fake_mail import _fake


class Command(BaseCommand):
    help = "검토 환경: 알 수 없는 답장의 시각 당기기"

    def add_arguments(self, parser: CommandParser) -> None:
        sub = parser.add_subparsers(dest="action", required=True)
        age = sub.add_parser("age")
        age.add_argument("--hours", type=float, default=24.0)

    def handle(self, *args: Any, **options: Any) -> None:
        _fake()
        at = now() - timedelta(hours=options["hours"])
        rows = ReplyMail.unscoped(reason="검토 환경: 답장 시각 당기기").filter(
            write__status=Write.Status.UNKNOWN
        )
        n = rows.update(unknown_since=at, looked_at=at)
        self.stdout.write(f"age unknown={n}")
