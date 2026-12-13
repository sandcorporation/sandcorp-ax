from django.urls import URLPattern, path

from accounts import views

app_name = "accounts"
urlpatterns: list[URLPattern] = [
    path("", views.home, name="home"),
    path("logout/", views.log_out, name="logout"),
    path("invites/<int:invite_id>/accept/", views.accept_invite, name="accept_invite"),
    path("ops/tenants/", views.ops_tenants, name="ops_tenants"),
    path("t/<slug:slug>/members/", views.tenant_members, name="members"),
    path("t/<slug:slug>/members/roles/", views.tenant_roles, name="roles"),
]
