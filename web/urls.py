from django.urls import URLPattern, URLResolver, path

from web import views

urlpatterns: list[URLPattern | URLResolver] = [
    path("assets/<path:path>", views.static, name="static"),
    path("logout/", views.log_out, name="logout"),
]
