from django.apps import AppConfig


class OrdersConfig(AppConfig):
    name = "orders"
    verbose_name = "주문 확인함"

    def ready(self) -> None:
        from orders import ai, report  # noqa: F401 — 기본 프롬프트 등록, 문서 렌더러 적재
