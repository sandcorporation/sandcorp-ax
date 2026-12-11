from django.urls import URLPattern, path

from orders import customer_writes_page, views

app_name = "orders"
urlpatterns: list[URLPattern] = [
    path("m/<str:message_id>/customer/", views.customer, name="customer"),
    path("writes/customers/", customer_writes_page.customer_writes, name="customer_writes"),
    path("prices/", views.prices, name="prices"),
    path("dispatch/", views.dispatch_board, name="dispatch"),
    path("dispatch/<int:printout_id>/", views.printout, name="printout"),
]
