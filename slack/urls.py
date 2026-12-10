from django.urls import URLPattern, path

from slack import views

app_name = "slack"
urlpatterns: list[URLPattern] = [path("back/", views.back, name="back")]
