"""연결 도우미 쪽 자료: 일감, 엑셀을 읽은 사본(시트별 줄), 장부 맞춤, 도우미가 마지막으로 온 때."""

from __future__ import annotations

from django.conf import settings
from django.db import models
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.ids import new_ulid
from sandcorp_kit.core.models import TenantScoped
from sandcorp_kit.storage.fields import KitFileField


class Snapshot(TenantScoped):
    """시트 하나의 마지막 사본. 읽은 시각은 서버 시각이고, 파일에서 만든 사본은 올린 때다."""

    class Source(models.TextChoices):
        HELPER = "helper", "도우미"
        FILE = "file", "파일"

    sheet = models.CharField(max_length=32)  # 종류 키(`SheetBinding.kind`)
    read_at = models.DateTimeField()
    digest = models.CharField(max_length=64)
    row_count = models.PositiveIntegerField(default=0)
    # 「도우미」가 한 번 된 사본은 파일로 덮지 않는다. `db_default` 는 겹쳐 배포 중 옛 판의 삽입용.
    source = models.CharField(
        max_length=8, choices=Source.choices, default=Source.HELPER, db_default=Source.HELPER
    )
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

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


class SheetBinding(TenantScoped):
    """종류 하나가 장부의 어느 탭인가. `version`(판)은 0 이면 확인 전, 1 이상이면 확인됨.

    확인된 것이 있는 종류의 사본만 받는다(`connector.snapshots.receive`).
    """

    kind = models.CharField(max_length=32)  # 공용 모형 종류(`common_model.KINDS`)나 DB 업무 키
    tab = models.CharField(max_length=100)
    id_col = models.CharField(max_length=3)  # 열 글자
    header_row = models.PositiveIntegerField(default=1)
    version = models.PositiveIntegerField(default=0)
    # CSV 에서 확인했다(탭 이름 = 파일 이름) — 도우미 머리 줄로 다시 확인하기 전엔 쓰지 않는다
    from_csv = models.BooleanField(default=False, db_default=False)

    class Meta:
        constraints = [  # noqa: RUF012 — Django Meta
            models.UniqueConstraint(fields=["tenant", "kind"], name="connector_sheetbinding_kind")
        ]

    def __str__(self) -> str:
        return f"{self.kind}={self.tab}#{self.version}"


class ColumnMap(TenantScoped):
    """장부의 열 하나 ↔ 모형 칸. `confirmed_at` 이 비면 제안일 뿐 맞춤이 아니다.

    `model_field` 가 빈 글이면 맞추지 않은 열이다 — 그 값은 사본에 넣지 않는다.
    `extra:<이름>` 이면 고객사가 정한 추가 칸이고, 역할(`role`)은 그런 줄에만 붙는다.
    """

    class Source(models.TextChoices):
        AI = "ai", "AI 제안"
        ADMIN = "admin", "관리자"
        MIGRATED = "migrated", "이전"

    class Role(models.TextChoices):
        TWIN = "twin", "동명 구분"
        OWNER = "owner", "넘길 담당자"

    kind = models.CharField(max_length=32)
    header = models.CharField(max_length=200, blank=True)  # 장부 머리(「이전」은 빈 글)
    column = models.CharField(max_length=3)  # 열 글자
    model_field = models.CharField(max_length=64, blank=True)
    role = models.CharField(max_length=16, choices=Role.choices, blank=True)
    # 고정 칸에서 옮긴 추가 칸의 옛 칸 이름. 마이그레이션을 되돌릴 때 그 칸으로 돌아간다.
    migrated_from = models.CharField(max_length=16, blank=True)
    source = models.CharField(max_length=16, choices=Source.choices)
    confirmed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    confirmed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [  # noqa: RUF012 — Django Meta
            models.UniqueConstraint(
                fields=["tenant", "kind", "column"], name="connector_columnmap_column"
            ),
            models.UniqueConstraint(
                fields=["tenant", "kind", "model_field"],
                condition=~models.Q(model_field=""),
                name="connector_columnmap_field",
            ),
            models.UniqueConstraint(
                fields=["tenant", "kind", "role"],
                condition=~models.Q(role=""),
                name="connector_columnmap_role",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.kind}.{self.column}→{self.model_field}"


class LedgerFile(TenantScoped):
    """올려 둔 장부 파일 자리 — .xlsx 마지막 하나(`tab` 이 빈 글)와 CSV 탭마다 마지막 하나."""

    tab = models.CharField(max_length=100, blank=True)
    file = KitFileField("ledger_file")
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    uploaded_at = models.DateTimeField()

    class Meta:
        constraints = [  # noqa: RUF012 — Django Meta
            models.UniqueConstraint(fields=["tenant", "tab"], name="connector_ledgerfile_tab")
        ]

    def __str__(self) -> str:
        return self.tab or "xlsx"


class SheetHeader(TenantScoped):
    """탭 하나의 머리 줄. `file` 이 없으면 도우미가, 있으면 올린 파일에서 읽었다."""

    tab = models.CharField(max_length=100)
    header_row = models.PositiveIntegerField()
    values = models.JSONField(default=list)  # 열 차례대로의 머리 글
    read_at = models.DateTimeField()
    file = models.ForeignKey(
        LedgerFile, null=True, blank=True, on_delete=models.CASCADE, related_name="+"
    )

    class Meta:
        constraints = [  # noqa: RUF012 — Django Meta
            models.UniqueConstraint(fields=["tenant", "tab"], name="connector_sheetheader_tab")
        ]

    def __str__(self) -> str:
        return f"{self.tab}:{self.header_row}"


class Job(TenantScoped):
    """도우미가 끌어가는 일감. 상태 쓰기는 `connector.jobs.MACHINE` 의 간선으로만."""

    class Kind(models.TextChoices):
        READ = "read", "지금 읽기"
        WRITE = "write", "엑셀 쓰기"
        HEADER = "header", "머리 줄 읽기"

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
    """확인한 건 하나의 쓰기 상태 — 보내는 곳(`target`)이 엑셀이면 일감, 메일 답장이면 `ReplyMail`.

    엑셀 쓰기는 일감이 끝날 때마다(`connector.writes`), 답장은 `mailgate.reply.reply_next` 로만
    상태가 바뀐다(`connector.replies`). 답장의 대기·실패는 엑셀과 같은 값을 쓴다.
    """

    class Target(models.TextChoices):
        EXCEL = "excel", "엑셀"
        MAIL_REPLY = "mail_reply", "메일 답장"

    class Status(models.TextChoices):
        WAITING = "waiting", "대기"
        DONE = "done", "완료"
        FAILED = "failed", "실패"
        MISMATCH = "mismatch", "불일치"
        MANUAL = "manual", "직접 넣음"
        # 메일 답장만
        SENDING = "sending", "보내는 중"
        SENT = "sent", "보냄"
        BOUNCED = "bounced", "반송"
        COMPLAINED = "complained", "수신 거부"
        UNKNOWN = "unknown", "알 수 없음"

    message = models.OneToOneField(
        "intake.Message", on_delete=models.PROTECT, related_name="excel_write"
    )
    target = models.CharField(max_length=16, choices=Target.choices, default=Target.EXCEL)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.WAITING)
    job = models.ForeignKey(Job, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    sheet = models.CharField(max_length=32)
    lines = models.JSONField(default=list)  # 쓸 줄 id 들(흐름이 원래 줄을 찾는 키)
    updated_at = models.DateTimeField(default=now)

    class Meta:
        constraints = [  # noqa: RUF012 — Django Meta
            models.CheckConstraint(
                condition=models.Q(target="mail_reply") | models.Q(job__isnull=False),
                name="connector_write_excel_job",
            )
        ]

    def __str__(self) -> str:
        return f"{self.message_id}:{self.status}"


class ReplyMail(TenantScoped):
    """메일 답장 쓰기(`Write` 1:1)의 보낼 메일. `message_id` 는 우리가 지은 `Message-ID` 다 —
    받은 메일이 우리 답장인지(루프) 가리고, 서비스에 결과를 묻는(`lookup`) 키다.

    `edition` 은 판 번호(다시 보내면 +1, 새 Outbox 행·새 `message_id`). `reason` 은 실패·반송
    이유(하루 상한으로 미룬 대기면 그 까닭). `rejected` 는 서비스가 받지 않아(`Rejected`) 실패한
    판 — 다시 보내지 않는다. `unknown_since` 는 알 수 없음에 든 때(24시간 뒤 사람 판정),
    `looked_at` 은 주기 `lookup` 을 마지막으로 한 때. `route`·`connection_id`·`account` 는 이 판을
    보내는 길(`OutletKind`)·연결 메일함(키트 `MailConnection`)·보낸 계정 주소 — 판을 만들 때 업무
    설정에서 정한다.
    """

    write = models.OneToOneField(Write, on_delete=models.CASCADE, related_name="reply")
    to = models.CharField(max_length=320)
    subject = models.CharField(max_length=998)
    text = models.TextField()
    message_id = models.CharField(max_length=300, db_index=True)
    edition = models.PositiveIntegerField(default=1)
    reason = models.CharField(max_length=500, blank=True)
    rejected = models.BooleanField(default=False)
    sent_at = models.DateTimeField(null=True, blank=True)
    unknown_since = models.DateTimeField(null=True, blank=True)
    looked_at = models.DateTimeField(null=True, blank=True)
    route = models.CharField(max_length=8, default="ours")
    connection_id = models.CharField(max_length=26, blank=True)
    account = models.CharField(max_length=320, blank=True)

    def __str__(self) -> str:
        return f"{self.write_id}#{self.edition}"
