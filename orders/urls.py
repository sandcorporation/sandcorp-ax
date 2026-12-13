from django.urls import URLPattern, path

from orders import customer_pages, customer_writes_page, views, word_pages

app_name = "orders"
urlpatterns: list[URLPattern] = [
    path("m/<str:message_id>/customer/", views.customer, name="customer"),
    path("writes/customers/", customer_writes_page.customer_writes, name="customer_writes"),
    path("customers/", customer_pages.customer_list, name="customers"),
    path("customers/<path:code>/", customer_pages.customer_detail, name="customer_detail"),
    path("words/", word_pages.words, name="words"),
    path("prices/", views.prices, name="prices"),
    path("dispatch/", views.dispatch_board, name="dispatch"),
    path("dispatch/<int:printout_id>/", views.printout, name="printout"),
]
