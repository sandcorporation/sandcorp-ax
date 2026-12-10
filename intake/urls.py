from django.urls import URLPattern, path

from intake import views

app_name = "intake"
urlpatterns: list[URLPattern] = [
    path("", views.inbox, name="inbox"),
    path("m/<str:message_id>/", views.decide, name="decide"),
    path("writes/", views.writes_page, name="writes"),
    path("handoffs/", views.handoffs, name="handoffs"),
    path("report/", views.report_page, name="report"),
    path("report.pdf", views.report_pdf, name="report_pdf"),
    path("api/ai", views.api_ai, name="api_ai"),
    path("api/pastes", views.api_pastes, name="api_pastes"),
    path("api/messages", views.api_messages, name="api_messages"),
]
