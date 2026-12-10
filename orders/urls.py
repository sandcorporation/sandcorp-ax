from django.urls import URLPattern, path

from orders import views

app_name = "orders"
urlpatterns: list[URLPattern] = [
    path("", views.inbox, name="inbox"),
    path("m/<str:message_id>/", views.decide, name="decide"),
    path("api/pastes", views.api_pastes, name="api_pastes"),
    path("api/messages", views.api_messages, name="api_messages"),
]
