from django.apps import AppConfig


class ConnectorConfig(AppConfig):
    name = "connector"
    verbose_name = "연결 도우미"

    def ready(self) -> None:
        from sandcorp_kit.core import outbox

        from connector import files, jobs, replies  # noqa: F401 — 저장 purpose·전이표·주기 작업 등록

        outbox.register(replies.TOPIC, replies.ReplyHandler())
