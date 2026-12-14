"""AI 비용·한도의 표기 하나(`usd`)와 지금 테넌트의 월 AI 한도 값.

화면·PDF·알림 문구는 모두 `usd`(템플릿 필터 `usd`)로 그린다. 단위는 저장 단위 USD 그대로.
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

from sandcorp_kit.ai.usage import MONTHLY_COST_RULE
from sandcorp_kit.usage.limits import effective

NO_LIMIT = "한도 없음"
# 월 한도를 넘었을 때 메일·Slack 카드·화면 위 경고가 함께 쓰는 말
LIMIT_STOPS = "이번 달은 AI가 글을 읽지 않습니다. 받은 글은 그대로 남으니 직접 채워 확인하세요."
_CENT = Decimal("0.01")


def usd(amount: Decimal | None) -> str:
    """`$1,234.50` 꼴. `None` 은 한도가 꺼진 것 — 「한도 없음」."""
    if amount is None:
        return NO_LIMIT
    amount = Decimal(amount)
    if 0 < abs(amount) < _CENT / 2:
        return "<$0.01"  # 0이 아닌 금액이 $0.00 으로 보이지 않게
    return f"${amount.quantize(_CENT, ROUND_HALF_UP):,.2f}"


def limit_usd() -> Decimal:
    """규칙에 걸린 월 한도 값(꺼져 있어도 값은 있다 — 설정 폼의 첫 값)."""
    return Decimal(effective(MONTHLY_COST_RULE).rule.limit) / 1_000_000


def monthly_limit() -> Decimal | None:
    """지금 걸린 월 한도. 규칙이 꺼져 있으면 `None`(한도 없음)."""
    rule = effective(MONTHLY_COST_RULE)
    return Decimal(rule.rule.limit) / 1_000_000 if rule.enabled else None
