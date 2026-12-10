"""운영자 화면: 테넌트의 흐름 고르기·켜기와 설정(「AI가 하지 않는 일」·월 AI 한도 값)."""

from __future__ import annotations

from decimal import Decimal

from django import forms
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.shortcuts import get_object_or_404, render
from sandcorp_kit.ai.usage import MONTHLY_COST_RULE
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.usage.limits import REASON_MAX, effective, set_limit
from sandcorp_kit.usage.models import UsageLimit

from accounts.access import operator_page
from intake import flows, report
from intake.models import FlowSettings


class FlowForm(forms.Form):
    flow = forms.ChoiceField(label="접수 흐름", choices=(), required=False)
    enabled = forms.BooleanField(label="흐름 켜기", required=False)
    ai_enabled = forms.BooleanField(label="AI 후보", required=False)
    ai_skip = forms.MultipleChoiceField(
        label="AI가 하지 않는 일",
        choices=(),
        widget=forms.CheckboxSelectMultiple,
        required=False,
    )

    def __init__(self, *args: object, flow: flows.Flow, **kwargs: object) -> None:
        super().__init__(*args, **kwargs)  # type: ignore[arg-type]
        self.fields["flow"].choices = flows.choices()  # type: ignore[attr-defined]
        skip = [(f.name, f.label) for f in flow.fields]
        self.fields["ai_skip"].choices = skip  # type: ignore[attr-defined]


NOT_AI = "AI가 하지 않는 일"


def flow_summary() -> list[tuple[str, str]]:
    """지금 테넌트의 흐름·한도 값 — 고객사 관리자에게는 읽기 전용으로 보인다."""
    flow = FlowSettings.current()
    chosen = flows.get(flow.flow)
    skip = [f.label for f in chosen.fields if f.name in flow.ai_skip]
    return [
        ("접수 흐름", chosen.label),
        ("흐름", "켜짐" if flow.enabled else "꺼짐"),
        ("AI 후보", "켜짐" if flow.ai_enabled else "꺼짐"),
        (NOT_AI, ", ".join(skip) or "없음"),
        ("월 AI 한도", f"{_limit_usd():.2f} USD"),
        ("이번 달 AI 비용", f"{report.ai_cost(report.month_of(None)):.2f} USD"),
    ]


def _limit_usd() -> Decimal:
    # 고객사 관리자는 설정 화면(LimitForm), 운영자는 kit #331 전까지 관리 명령 set_ai_limit.
    return Decimal(effective(MONTHLY_COST_RULE).rule.limit) / 1_000_000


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
    return {"usd": _limit_usd(), "version": 0 if row is None else row.version}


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


@operator_page
def tenant_flow(request: HttpRequest, slug: str) -> HttpResponse:
    tenant = get_object_or_404(Tenant, slug=slug)
    with with_tenant(tenant):
        settings = FlowSettings.current()
        initial = {
            "flow": flows.get(settings.flow).key,
            "enabled": settings.enabled,
            "ai_enabled": settings.ai_enabled,
            "ai_skip": settings.ai_skip,
        }
        form = FlowForm(request.POST or None, initial=initial, flow=flows.get(settings.flow))
        if request.method == "POST" and form.is_valid():
            settings.flow = form.cleaned_data["flow"] or settings.flow
            settings.enabled = form.cleaned_data["enabled"]
            settings.ai_enabled = form.cleaned_data["ai_enabled"]
            settings.ai_skip = list(form.cleaned_data["ai_skip"])
            settings.save()
            return HttpResponseRedirect(request.path, status=303)
        context = {"tenant": tenant, "form": form, "limit_usd": _limit_usd()}
        return render(request, "intake/ops_flow.html", context)
