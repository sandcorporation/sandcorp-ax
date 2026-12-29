"""경영진 한 장 보고서: 한 달의 처리 건수·건당 확인 시간·쓰기 실패·불일치·AI 비용(원장에서)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation

from django.template.loader import render_to_string
from django.utils import timezone
from sandcorp_kit.core.clock import now
from sandcorp_kit.documents import render
from sandcorp_kit.documents.templates import wrap_html

from accounts.money import monthly_limit
from intake import services
from intake.models import LedgerEntry, Paste

A = LedgerEntry.Action


@dataclass(frozen=True)
class Report:
    month: date
    confirmed: int
    skipped: int
    seconds: float | None
    failed: int
    mismatch: int
    ai_runs: int
    ai_cost_usd: Decimal
    # 지금 걸린 월 한도(꺼져 있으면 None). 한도는 이력이 없어 어느 달을 보든 지금 값이다.
    ai_limit_usd: Decimal | None


def month_of(raw: str | None) -> date:
    """`YYYY-MM` → 그 달 1일. 비었거나 틀리면 이번 달."""
    try:
        y, m = (raw or "").split("-")
        return date(int(y), int(m), 1)
    except ValueError:
        return timezone.localdate(now()).replace(day=1)


def bounds(month: date) -> tuple[datetime, datetime]:
    nxt = date(month.year + month.month // 12, month.month % 12 + 1, 1)
    tz = timezone.get_current_timezone()
    return datetime.combine(month, time(), tz), datetime.combine(nxt, time(), tz)


def _cost(raw: object) -> Decimal:
    try:
        return Decimal(str(raw))
    except InvalidOperation:
        return Decimal(0)


def ai_cost(month: date) -> Decimal:
    """그달 AI 후보 비용(USD)."""
    start, end = bounds(month)
    ai = LedgerEntry.objects.filter(at__gte=start, at__lt=end, action=A.AI_SUGGESTED)
    return sum((_cost(d.get("cost_usd")) for d in ai.values_list("data", flat=True)), Decimal(0))


def build(month: date) -> Report:
    start, end = bounds(month)
    entries = LedgerEntry.objects.filter(at__gte=start, at__lt=end)

    def count(action: str) -> int:
        return entries.filter(action=action).count()

    ai = list(entries.filter(action=A.AI_SUGGESTED).values_list("data", flat=True))
    pastes = Paste.objects.filter(pasted_at__gte=start, pasted_at__lt=end)
    return Report(
        month=month,
        confirmed=count(A.CONFIRMED),
        skipped=count(A.SKIPPED),
        seconds=services.median_seconds_per_message(pastes),
        failed=count(A.WRITE_FAILED),
        mismatch=count(A.WRITE_MISMATCH),
        ai_runs=len(ai),
        ai_cost_usd=ai_cost(month),
        ai_limit_usd=monthly_limit(),
    )


CSS = """
@page { size: A4; margin: 18mm; }
h1 { font-size: 18pt; margin: 0 0 4mm; }
.meta { color: #59636e; margin: 0 0 8mm; }
dl { display: grid; grid-template-columns: 45mm 1fr; gap: 4mm 6mm; font-size: 13pt; }
dt { color: #59636e; }
dd { margin: 0; font-weight: 700; }
dd small { font-weight: 400; color: #59636e; }
"""


def pdf(report: Report, tenant_name: str) -> bytes:
    """키트 문서 렌더러로 PDF 한 장. 실패는 `RenderFailed`."""
    body = render_to_string(
        "intake/report_pdf.html", {"r": report, "tenant_name": tenant_name, "at": now()}
    )
    title = f"{tenant_name} {report.month:%Y-%m} 보고서"
    return render.render(wrap_html(body, title=title, css=CSS), {}).pdf
