"""URL.

검토용 URL 은 다른 모듈에서 `from config.urls import *` 뒤 `urlpatterns += [...]` 로만 더한다.
오류 화면(handler403·404·500)은 여기 하나다.
"""

from django.urls import URLPattern, URLResolver, include, path
from ninja import NinjaAPI
from sandcorp_kit.auth.http import social_router
from sandcorp_kit.core.api import install
from sandcorp_kit.core.http import health_router
from sandcorp_kit.mailbox.http import router as mailbox_router
from sandcorp_kit.perm.check import current_principal
from sandcorp_kit.slack.http import router as slack_router

from intake import flow_defs, mailbox_link, ops
from mailgate.views import mail_webhook

handler403 = "web.views.forbidden"
handler404 = "web.views.not_found"
handler500 = "web.views.server_error"

# 키트 HTTP(django-ninja). 문서 화면은 열지 않는다.
api = NinjaAPI(title="ax", docs_url=None, openapi_url=None)
install(api)
api.add_router("", health_router())
# 사람 로그인은 sandcorp-auth(OIDC) 하나뿐이다. 시작·콜백만 열고 신원 연결(link)은 받지 않는다.
api.add_router("kit/auth/", social_router(link=False))
# Slack 앱이 부르는 길(`interactivity/`·`events/`)과 OAuth 콜백. 테넌트는 키트가 서명된 본문·
# state 줄로만 정한다 — 앱의 테넌트 해석기(`/t/<slug>/`·기계 자격)는 이 경로에서 내지 않는다.
api.add_router("kit/slack/", slack_router(current_principal))
# 메일 계정 연결(Gmail·Outlook) 입구와 OAuth 콜백. 콜백의 테넌트는 키트가 state 줄로만 정한다.
api.add_router("kit/mailbox/", mailbox_router(current_principal))

urlpatterns: list[URLPattern | URLResolver] = [
    path("", include("web.urls")),
    path("", include("accounts.urls")),
    path("t/<slug:slug>/", include("intake.urls")),
    path("t/<slug:slug>/", include("orders.urls")),
    path("helper/", include("connector.urls")),
    # 메일 서비스 웹훅 — 로그인·테넌트 없이 서명이 인증이다.
    path("hooks/mail/", mail_webhook, name="mail_webhook"),
    path("slack/", include("slack.urls")),
    path("mailbox/back/", mailbox_link.back, name="mailbox_back"),
    path("ops/tenants/<slug:slug>/flow/", ops.tenant_flow, name="ops_flow"),
    path("ops/tenants/<slug:slug>/flow/<str:flow>/", ops.tenant_flow, name="ops_flow_of"),
    path("ops/tenants/<slug:slug>/defs/new/", flow_defs.new_def, name="ops_def_new"),
    path("ops/tenants/<slug:slug>/defs/<str:key>/", flow_defs.show_def, name="ops_def"),
    path("ops/tenants/<slug:slug>/defs/<str:key>/edit/", flow_defs.edit_def, name="ops_def_edit"),
    # 키트 API 를 뿌리에 붙인다(경로가 `kit/…` 그대로). 앱 URL 뒤에 둔다.
    path("", api.urls),
]
