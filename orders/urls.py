from django.urls import URLPattern, path

from orders import views

app_name = "orders"
urlpatterns: list[URLPattern] = [
    path("", views.inbox, name="inbox"),
    path("m/<str:message_id>/", views.decide, name="decide"),
    path("handoffs/", views.handoffs, name="handoffs"),
    path("prices/", views.prices, name="prices"),
    path("dispatch/", views.dispatch_board, name="dispatch"),
    path("dispatch/<int:printout_id>/", views.printout, name="printout"),
    path("report/", views.report_page, name="report"),
    path("report.pdf", views.report_pdf, name="report_pdf"),
    path("api/pastes", views.api_pastes, name="api_pastes"),
    path("api/messages", views.api_messages, name="api_messages"),
]
