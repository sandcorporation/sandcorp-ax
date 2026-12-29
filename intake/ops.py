"""운영자 화면: 테넌트의 업무마다 켜기·AI 설정(「AI가 하지 않는 일」)과 월 AI 한도 값,
최근 24시간 버린 Slack 카드 알림 수·못 고친 Slack 카드 수."""

from __future__ import annotations

from datetime import timedelta

from django import forms
from django.http import Http404, HttpRequest, HttpResponse, HttpResponseRedirect
from django.shortcuts import get_object_or_404, render
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Tenant

from accounts.access import operator_page
from accounts.money import monthly_limit, usd
from accounts.screens import NOT_AI
from intake import flow_defs, flows, report, slack_expiry
from intake.models import FlowSettings

SLACK_WINDOW = timedelta(hours=24)


class FlowForm(forms.Form):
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
        skip = [(f.name, f.label) for f in flow.fields]
        self.fields["ai_skip"].choices = skip  # type: ignore[attr-defined]


def flow_summary() -> list[tuple[str, str]]:
    """지금 테넌트의 첫 켜진 업무·한도 값 — 고객사 관리자에게는 읽기 전용으로 보인다."""
    chosen = flows.current()
    flow = FlowSettings.current(chosen.key)
    skip = [f.label for f in chosen.fields if f.name in flow.ai_skip]
    return [
        ("업무 흐름", chosen.label),
        ("흐름", "켜짐" if flow.enabled else "꺼짐"),
        ("AI 후보", "켜짐" if flow.ai_enabled else "꺼짐"),
        (NOT_AI, ", ".join(skip) or "없음"),
        ("월 AI 한도", usd(monthly_limit())),
        ("이번 달 AI 비용", usd(report.ai_cost(report.month_of(None)))),
    ]


FLOW_SAVED_KEY = "ax_ops_flow_saved"


@operator_page
def tenant_flow(request: HttpRequest, slug: str, flow: str = "") -> HttpResponse:
    """업무 하나의 켜기·AI 설정. 키가 없으면 첫 업무. 옆에 테넌트의 업무 표."""
    tenant = get_object_or_404(Tenant, slug=slug)
    with with_tenant(tenant):
        try:
            chosen = flows.find(flow) if flow else flows.available()[0]
        except flows.Unknown:
            raise Http404 from None
        settings = FlowSettings.current(chosen.key)
        initial = {
            "enabled": settings.enabled,
            "ai_enabled": settings.ai_enabled,
            "ai_skip": settings.ai_skip,
        }
        form = FlowForm(request.POST or None, initial=initial, flow=chosen)
        if request.method == "POST" and form.is_valid():
            settings.enabled = form.cleaned_data["enabled"]
            settings.ai_enabled = form.cleaned_data["ai_enabled"]
            settings.ai_skip = list(form.cleaned_data["ai_skip"])
            settings.save()
            request.session[FLOW_SAVED_KEY] = "저장했습니다."
            return HttpResponseRedirect(request.path, status=303)
        context = {
            "tenant": tenant,
            "saved": request.session.pop(FLOW_SAVED_KEY, ""),
            "form": form,
            "chosen": chosen,
            "flows": flow_defs.flow_rows(),
            "limit_usd": monthly_limit(),
            "slack_failed": slack_expiry.dropped(now() - SLACK_WINDOW),
            "slack_unfixed": slack_expiry.unfixed(now() - SLACK_WINDOW),
        }
        return render(request, "intake/ops_flow.html", context)
