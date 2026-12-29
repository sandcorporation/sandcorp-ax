from django.apps import AppConfig


class ConnectorConfig(AppConfig):
    name = "connector"
    verbose_name = "연결 도우미"

    def ready(self) -> None:
        from django.db.models import Q

        from accounts import tenants
        from connector import files, jobs  # noqa: F401 — 저장 purpose·전이표 등록
        from connector.models import ColumnMap, Job, SheetBinding

        # 빈 테넌트와 함께 지우는 행: 머리 줄 읽기 요청은 대기 기록, 칸 맞춤은 설정이다(#387).
        tenants.disposable(Job, Q(kind=Job.Kind.HEADER))
        tenants.disposable(SheetBinding)
        tenants.disposable(ColumnMap)
