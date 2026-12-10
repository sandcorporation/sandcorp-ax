from django.apps import AppConfig


class IntakeConfig(AppConfig):
    name = "intake"
    verbose_name = "확인함"

    def ready(self) -> None:
        from intake import report  # noqa: F401 — 문서 렌더러 적재(키트 등록부가 닫히기 전)
