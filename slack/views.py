"""Slack 승인 화면에서 돌아오는 길(키트 `SLACK.RETURN_URL`).

키트 콜백이 설치를 끝내고 `?slack=connected|error&reason=…` 로 보낸다. 테넌트 주소 이름은 연결을
시작할 때 세션에 적어 둔 것(`slack.link.BACK_KEY`)이다 — 결과 알림을 남기고 흐름 설정으로 보낸다.
"""

from __future__ import annotations

from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.urls import reverse
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Tenant

from intake import shell
from intake.flow_settings import FOCUS
from slack import cards
from slack.link import BACK_KEY
from slack.models import SlackChannels

CONNECTED = "Slack을 연결했습니다"
REFUSED = {
    "cancelled": "Slack 연결을 취소했습니다. 다시 연결하세요.",
    "state_mismatch": "연결 요청이 맞지 않습니다. 이 화면에서 다시 연결하세요.",
    "team_taken": "이 워크스페이스는 이미 다른 AX 회사에 연결돼 있습니다.",
    "already_connected": "다른 워크스페이스가 연결돼 있습니다. 연결을 끊고 다시 연결하세요.",
}
SLACK_ERROR = "Slack이 연결을 끝내지 못했습니다. 다시 연결하세요."


def back(request: HttpRequest) -> HttpResponse:
    slug = request.session.pop(BACK_KEY, "")
    tenant = Tenant.objects.filter(slug=slug).first() if slug else None
    if tenant is None or not request.user.is_authenticated:
        return HttpResponseRedirect("/", status=303)
    if request.GET.get("slack") == "connected":
        with with_tenant(tenant):
            channels = SlackChannels.current()
            channels.connected_by = request.user
            channels.save()
            cards.post_backlog()  # 끊긴 동안 온 확인 대기 건
        shell.notify(request, CONNECTED, focus=FOCUS)
    else:
        shell.notify(request, REFUSED.get(request.GET.get("reason", ""), SLACK_ERROR), focus=FOCUS)
    return HttpResponseRedirect(
        reverse("intake:flow_settings", kwargs={"slug": tenant.slug}), status=303
    )
