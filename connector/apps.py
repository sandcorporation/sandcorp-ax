from django.apps import AppConfig


class ConnectorConfig(AppConfig):
    name = "connector"
    verbose_name = "연결 도우미"

    def ready(self) -> None:
        from sandcorp_kit.core import outbox, worker

        from connector import jobs, replies  # noqa: F401 — 일감 전이표 등록

        outbox.register(replies.TOPIC, replies.ReplyHandler())
        worker.add_step(replies.look_unknown)  # 알 수 없는 답장 10분마다 lookup
