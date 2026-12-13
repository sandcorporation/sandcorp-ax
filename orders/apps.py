from django.apps import AppConfig


class OrdersConfig(AppConfig):
    name = "orders"
    verbose_name = "주문"

    def ready(self) -> None:
        from sandcorp_kit.core import outbox

        from connector import writes
        from intake import flows
        from orders import ledger_writes, suggest
        from orders.flow import OrderFlow

        flows.register(OrderFlow())
        writes.on_job_end(ledger_writes.follow)
        outbox.register(suggest.TOPIC, suggest.SuggestHandler())
