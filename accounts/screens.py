"""accounts 화면(업무 공간 목록·설정·운영)이 업무 화면에서 받는 것 — `intake.apps` 가 꽂는다."""

from __future__ import annotations

from typing import Any, Protocol

from django.http import HttpRequest

NOT_AI = "AI가 하지 않는 일"  # `flow_summary` 의 항목 이름 — 설정 화면이 목록으로 따로 그린다


class Screens(Protocol):
    def home_url(self, slug: str) -> str:
        """업무 공간에 들어가면 처음 여는 화면."""
        ...

    def flow_settings_url(self, slug: str) -> str: ...

    def operator_url(self, slug: str) -> str:
        """운영자가 테넌트 하나의 업무 설정을 여는 화면."""
        ...

    def context(self, request: HttpRequest, tab: str) -> dict[str, Any]:
        """화면 틀(`web/app.html`) 문맥."""
        ...

    def flow_summary(self) -> list[tuple[str, str]]:
        """지금 테넌트의 업무·한도 값(항목 이름, 값)."""
        ...


_screens: Screens | None = None


def screens() -> Screens:
    if _screens is None:
        raise RuntimeError("업무 화면이 등록되지 않았습니다")
    return _screens


def use(new: Screens) -> None:
    global _screens
    _screens = new
