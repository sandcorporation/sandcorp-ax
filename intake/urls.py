from django.urls import URLPattern, path

from intake import flow_settings, ledger_map_page, mailbox_page, views

app_name = "intake"
urlpatterns: list[URLPattern] = [
    path("", views.inbox, name="inbox"),
    path("w/<str:flow>/", views.inbox, name="flow_inbox"),
    path("w/<str:flow>/writes/", views.writes_page, name="flow_writes"),
    path("w/<str:flow>/writes/export/", views.writes_export, name="writes_export"),
    path("w/<str:flow>/writes/close/", views.writes_close, name="writes_close"),
    path("w/<str:flow>/c/<str:message_id>/", views.case_page, name="flow_case"),
    path("m/<str:message_id>/", views.decide, name="decide"),
    path("writes/", views.writes_page, name="writes"),
    path("handoffs/", views.handoffs, name="handoffs"),
    path("report/", views.report_page, name="report"),
    path("settings/flow/", flow_settings.flow_settings, name="flow_settings"),
    path("settings/mailbox/", mailbox_page.mailbox_page, name="mailbox"),
    path("settings/ledger-map/", ledger_map_page.ledger_map, name="ledger_map"),
    path("settings/ledger-map/upload/", ledger_map_page.ledger_upload, name="ledger_upload"),
    path("report.pdf", views.report_pdf, name="report_pdf"),
    path("api/ai", views.api_ai, name="api_ai"),
    path("api/pastes", views.api_pastes, name="api_pastes"),
    path("api/messages", views.api_messages, name="api_messages"),
]
