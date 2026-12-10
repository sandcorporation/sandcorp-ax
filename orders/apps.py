from django.apps import AppConfig


class OrdersConfig(AppConfig):
    name = "orders"
    verbose_name = "주문"

    def ready(self) -> None:
        from intake import flows
        from orders.flow import OrderFlow

        flows.register(OrderFlow())
