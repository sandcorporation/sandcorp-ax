"""운영자 화면: 테넌트의 흐름 켜기와 설정(「AI가 하지 않는 일」·월 AI 한도 값)."""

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
from orders.models import FlowSettings


class FlowForm(forms.Form):
    enabled = forms.BooleanField(label="흐름 켜기", required=False)
    ai_enabled = forms.BooleanField(label="AI 후보", required=False)
    ai_skip = forms.MultipleChoiceField(
        label="AI가 하지 않는 일",
        choices=FlowSettings.Field.choices,
        widget=forms.CheckboxSelectMultiple,
        required=False,
    )


def flow_summary() -> list[tuple[str, str]]:
    """지금 테넌트의 흐름·한도 값 — 고객사 관리자에게는 읽기 전용으로 보인다."""
    flow = FlowSettings.current()
    skip = [str(label) for value, label in FlowSettings.Field.choices if value in flow.ai_skip]
    return [
        ("흐름", "켜짐" if flow.enabled else "꺼짐"),
        ("AI 후보", "켜짐" if flow.ai_enabled else "꺼짐"),
        ("AI가 하지 않는 일", ", ".join(skip) or "없음"),
        ("월 AI 한도", f"{_limit_usd():.2f} USD"),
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
            "enabled": settings.enabled,
            "ai_enabled": settings.ai_enabled,
            "ai_skip": settings.ai_skip,
        }
        form = FlowForm(request.POST or None, initial=initial)
        if request.method == "POST" and form.is_valid():
            settings.enabled = form.cleaned_data["enabled"]
            settings.ai_enabled = form.cleaned_data["ai_enabled"]
            settings.ai_skip = list(form.cleaned_data["ai_skip"])
            settings.save()
            return HttpResponseRedirect(request.path, status=303)
        context = {"tenant": tenant, "form": form, "limit_usd": _limit_usd()}
        return render(request, "orders/ops_flow.html", context)
