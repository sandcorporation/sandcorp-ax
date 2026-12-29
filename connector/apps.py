from django.apps import AppConfig


class ConnectorConfig(AppConfig):
    name = "connector"
    verbose_name = "연결 도우미"

    def ready(self) -> None:
        from connector import files, jobs  # noqa: F401 — 저장 purpose·전이표 등록
