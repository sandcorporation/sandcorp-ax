from django.apps import AppConfig


class ConnectorConfig(AppConfig):
    name = "connector"
    verbose_name = "연결 도우미"

    def ready(self) -> None:
        from sandcorp_kit.core import outbox

        from connector import jobs, replies  # noqa: F401 — 일감 전이표·주기 작업 등록

        outbox.register(replies.TOPIC, replies.ReplyHandler())
