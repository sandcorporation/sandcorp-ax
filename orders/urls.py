from django.urls import URLPattern, path

from orders import views

app_name = "orders"
urlpatterns: list[URLPattern] = [
    path("m/<str:message_id>/customer/", views.customer, name="customer"),
    path("prices/", views.prices, name="prices"),
    path("dispatch/", views.dispatch_board, name="dispatch"),
    path("dispatch/<int:printout_id>/", views.printout, name="printout"),
]
