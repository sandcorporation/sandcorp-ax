"""`manage.py eval_reading <slug> <모형> [예문…]` — 평가 묶음을 실제 AI 로 읽혀 칸마다 판정한다.

예문은 id · `open`(기본, `cases.json`) · `holdout`(`holdout.json`, 비면 멈춘다) · `all`.
표준 입력에 `{"common": …, "case": …, "items": …}` 를 주면 그 규칙 글로 바꿔 읽는다. 시연 테넌트에
`load_reference <slug> orders/evals/reference.json` 을 먼저 한 번 돌린다.
"""

from __future__ import annotations

import json
import sys
from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.core.ops import system_principal

from accounts.tenants import is_demo
from orders import evaluation, reading


def _rules(text: str) -> dict[str, str]:
    """표준 입력의 프롬프트 안. 비면 지금 프롬프트다."""
    if not text.strip():
        return {}
    try:
        data = json.loads(text)
    except json.JSONDecodeError as error:
        raise CommandError(f"프롬프트 안이 JSON 이 아니다: {error}") from error
    known = reading.TRIAL_PARTS
    if not isinstance(data, dict) or not all(
        k in known and isinstance(v, str) for k, v in data.items()
    ):
        raise CommandError(f"프롬프트 안은 {', '.join(known)} 칸의 글만 받는다")
    return data


class Command(BaseCommand):
    help = "평가 묶음을 읽혀 칸마다 맞음·물음·말없이 틀림을 낸다(실행당 2달러까지)."
    stealth_options = ("stdin",)

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("slug")
        parser.add_argument("model", choices=evaluation.MODELS)
        parser.add_argument("cases", nargs="*")

    def handle(self, *args: Any, slug: str, model: str, cases: list[str], **options: Any) -> None:
        tenant = Tenant.objects.filter(slug=slug).first()
        if tenant is None:
            raise CommandError(f"테넌트 없음: {slug}")
        if not is_demo(tenant):
            raise CommandError(f"시연 테넌트가 아니다: {slug}")
        evalset = evaluation.load()
        try:
            chosen = evalset.pick(cases)
        except ValueError as error:
            raise CommandError(str(error)) from error
        stdin = options.get("stdin") or sys.stdin
        rules = _rules("" if stdin.isatty() else stdin.read())
        with with_tenant(tenant):
            if differs := evaluation.mismatch():
                raise CommandError(
                    f"{' · '.join(differs)}이(가) 묶음과 다르다 — load_reference 로 "
                    f"{evaluation.REFERENCE.name} 을 먼저 싣는다"
                )
            report = evaluation.run(
                system_principal("eval_reading", "cli"), evalset, chosen, model, rules
            )
        self.stdout.write(evaluation.render(report))
