from django.urls import URLPattern, path

from orders import views

app_name = "orders"
urlpatterns: list[URLPattern] = [
    path("", views.inbox, name="inbox"),
    path("api/pastes", views.api_pastes, name="api_pastes"),
]
