"""`accounts.screens.Screens` 의 구현 — 앱 ready 가 꽂는다."""

from __future__ import annotations

from typing import Any

from django.http import HttpRequest
from django.urls import reverse

from intake import ops, shell


class IntakeScreens:
    def home_url(self, slug: str) -> str:
        return reverse("intake:inbox", kwargs={"slug": slug})

    def flow_settings_url(self, slug: str) -> str:
        return reverse("intake:flow_settings", kwargs={"slug": slug})

    def operator_url(self, slug: str) -> str:
        return reverse("ops_flow", kwargs={"slug": slug})

    def context(self, request: HttpRequest, tab: str) -> dict[str, Any]:
        return shell.context(request, tab)

    def flow_summary(self) -> list[tuple[str, str]]:
        return ops.flow_summary()
