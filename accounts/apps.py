from django.apps import AppConfig


class AccountsConfig(AppConfig):
    name = "accounts"
    verbose_name = "테넌트·직원"

    def ready(self) -> None:
        from sandcorp_kit.core import worker

        from accounts import tenants

        worker.add_step(tenants.outbox_step)
