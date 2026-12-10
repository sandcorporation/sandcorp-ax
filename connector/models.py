"""연결 도우미 쪽 자료: 일감, 엑셀을 읽은 사본(시트별 줄), 도우미가 마지막으로 온 때."""

from __future__ import annotations

from django.db import models
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.ids import new_ulid
from sandcorp_kit.core.models import TenantScoped


class Sheet(models.TextChoices):
    CUSTOMERS = "customers", "거래처"
    PRODUCTS = "products", "품목"
    ORDERS = "orders", "주문장부"


class Snapshot(TenantScoped):
    """시트 하나의 마지막 사본. 읽은 시각은 서버 시각이다."""

    sheet = models.CharField(max_length=16, choices=Sheet.choices)
    read_at = models.DateTimeField()
    digest = models.CharField(max_length=64)
    row_count = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [  # noqa: RUF012 — Django Meta
            models.UniqueConstraint(fields=["tenant", "sheet"], name="connector_snapshot_sheet")
        ]

    def __str__(self) -> str:
        return f"{self.sheet}@{self.read_at:%H:%M}"


class SnapshotRow(TenantScoped):
    """사본의 한 줄. `key` 는 id 칸 값(빈 줄은 ""), 같은 key 두 줄은 둘 다 불일치."""

    snapshot = models.ForeignKey(Snapshot, on_delete=models.CASCADE, related_name="rows")
    row = models.PositiveIntegerField()
    key = models.CharField(max_length=64, blank=True)
    values = models.JSONField(default=dict)
    mismatch = models.BooleanField(default=False)

    class Meta:
        ordering = ("row",)
        indexes = [models.Index(fields=["snapshot", "key"])]  # noqa: RUF012 — Django Meta

    def __str__(self) -> str:
        return f"{self.snapshot_id}:{self.row}"


class Job(TenantScoped):
    """도우미가 끌어가는 일감. 상태 쓰기는 `connector.jobs.MACHINE` 의 간선으로만."""

    class Kind(models.TextChoices):
        READ = "read", "지금 읽기"
        WRITE = "write", "엑셀 쓰기"

    class Status(models.TextChoices):
        OPEN = "open", "대기"
        LEASED = "leased", "집힘"
        WRITING = "writing", "쓰는 중"
        DONE = "done", "끝남"
        FAILED = "failed", "실패"
        MISMATCH = "mismatch", "불일치"
        CLOSED = "closed", "닫힘"

    id = models.CharField(primary_key=True, max_length=26, default=new_ulid, editable=False)
    kind = models.CharField(max_length=16, choices=Kind.choices)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.OPEN)
    payload = models.JSONField(default=dict, blank=True)
    result = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(default=now)
    locked_until = models.DateTimeField(null=True, blank=True)
    attempts = models.PositiveIntegerField(default=0)
    done_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ("created_at",)

    def __str__(self) -> str:
        return f"{self.kind}:{self.id}"


class Helper(TenantScoped):
    """테넌트의 도우미가 마지막으로 온 때와 판 번호."""

    client_id = models.CharField(max_length=200)
    version = models.CharField(max_length=32, blank=True)
    seen_at = models.DateTimeField()

    class Meta:
        constraints = [  # noqa: RUF012 — Django Meta
            models.UniqueConstraint(fields=["tenant"], name="connector_helper_tenant")
        ]

    def __str__(self) -> str:
        return self.client_id


class Write(TenantScoped):
    """확인한 주문 하나의 엑셀 쓰기 상태. 일감이 끝날 때마다 따라 바뀐다(`connector.writes`)."""

    class Status(models.TextChoices):
        WAITING = "waiting", "대기"
        DONE = "done", "완료"
        FAILED = "failed", "실패"
        MISMATCH = "mismatch", "불일치"
        MANUAL = "manual", "직접 넣음"

    message = models.OneToOneField(
        "orders.Message", on_delete=models.PROTECT, related_name="excel_write"
    )
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.WAITING)
    job = models.ForeignKey(Job, on_delete=models.PROTECT, related_name="+")
    lines = models.JSONField(default=list)  # 쓸 줄 id 들
    updated_at = models.DateTimeField(default=now)

    def __str__(self) -> str:
        return f"{self.message_id}:{self.status}"
