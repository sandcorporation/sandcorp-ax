from django.apps import AppConfig
from django.contrib.auth.signals import user_logged_in


class WebConfig(AppConfig):
    name = "web"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self) -> None:
        from web.login_mark import renew

        user_logged_in.connect(renew, dispatch_uid="ax_login_mark")
