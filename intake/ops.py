"""운영자 화면: 테넌트의 흐름 고르기·켜기와 설정(「AI가 하지 않는 일」·월 AI 한도 값)."""

from __future__ import annotations

from decimal import Decimal

from django import forms
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.shortcuts import get_object_or_404, render
from sandcorp_kit.ai.usage import MONTHLY_COST_RULE
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.usage.limits import effective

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
    # kit #331 기다림: 운영자가 웹에서 한도 값을 쓰는 길이 없어 관리 명령 set_ai_limit 으로 쓴다.
    return Decimal(effective(MONTHLY_COST_RULE).rule.limit) / 1_000_000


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
