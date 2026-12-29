"""AI 비용·한도의 표기 하나(`usd`)와 지금 테넌트의 월 AI 한도 값·바꾸기 폼.

화면·PDF·알림 문구는 모두 `usd`(템플릿 필터 `usd`)로 그린다. 단위는 저장 단위 USD 그대로.
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

from django import forms
from sandcorp_kit.ai.usage import MONTHLY_COST_RULE
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.usage.limits import REASON_MAX, effective, set_limit
from sandcorp_kit.usage.models import UsageLimit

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


# 고객사 관리자는 설정 화면(LimitForm), 운영자는 kit #331 전까지 관리 명령 set_ai_limit.
class LimitForm(forms.Form):
    """설정 화면의 월 AI 한도 바꾸기 — 값은 키트 `set_limit`(스코프 `usage.manage`)이 쓴다."""

    usd = forms.DecimalField(
        label="월 AI 한도 (USD)", min_value=Decimal(0), max_digits=12, decimal_places=2
    )
    reason = forms.CharField(label="바꾼 까닭", max_length=REASON_MAX, strip=True)
    version = forms.IntegerField(min_value=0, widget=forms.HiddenInput)


def limit_initial() -> dict[str, object]:
    """폼 첫 값 — 지금 한도와 읽은 판(행이 없으면 0)."""
    row = UsageLimit.objects.filter(rule_key=MONTHLY_COST_RULE).only("version").first()
    return {"usd": limit_usd(), "version": 0 if row is None else row.version}


def set_monthly_limit(principal: Principal, form: LimitForm) -> None:
    """한도를 바꾼다. 켜짐·모드는 지금 값 그대로, 그새 남이 바꿨으면 `LimitConflict`."""
    data = form.cleaned_data
    set_limit(
        principal,
        MONTHLY_COST_RULE,
        limit=int(data["usd"] * 1_000_000),
        enabled=effective(MONTHLY_COST_RULE).enabled,
        reason=data["reason"],
        version=data["version"],
    )
