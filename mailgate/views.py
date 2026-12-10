"""`POST /hooks/mail/` — 메일 서비스 웹훅. 로그인·테넌트 없이 서명이 인증이다.

주소가 `/t/<slug>/`·보호 경로(`/helper/`) 밖이라 테넌트 해석기·기계 자격이 붙지 않는다. 테넌트는
뒤 단계가 받는 주소로 정한다.
"""

from __future__ import annotations

from django.http import HttpRequest, HttpResponse, JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST
from sandcorp_kit.core.ext.errors import SlotMisconfigured

from mailgate import webhook
from mailgate.service import BadPayload, BadSignature, service


@csrf_exempt
@require_POST
def mail_webhook(request: HttpRequest) -> HttpResponse:
    try:
        svc = service()
    except SlotMisconfigured:
        return JsonResponse({"error": "mail_service_off"}, status=404)
    try:
        outcome = webhook.receive(svc, dict(request.headers), request.body)
    except BadSignature:
        return JsonResponse({"error": "invalid_signature"}, status=401)
    except BadPayload:
        return JsonResponse({"error": "invalid_payload"}, status=400)
    return JsonResponse({"status": outcome})
