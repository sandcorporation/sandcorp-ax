from django.apps import AppConfig


class IntakeConfig(AppConfig):
    name = "intake"
    verbose_name = "확인할 건"

    def ready(self) -> None:
        from sandcorp_kit.core import outbox

        from intake import ai, config_flow, report  # noqa: F401 — 문서 렌더러 적재(키트 등록부가 닫히기 전)

        outbox.register(ai.TOPIC, ai.SuggestHandler())
