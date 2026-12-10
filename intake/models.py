"""확인할 건 틀의 모델. 모두 `TenantScoped` — 기본 매니저가 문맥 테넌트로 거른다.

원장(`LedgerEntry`)은 기록하는 곳이다. 정본은 고객사의 기존 도구(엑셀)다. 흐름마다 다른 값
(초안 칸·확인 결과)은 JSON 으로 담고, 흐름 고유의 표는 흐름 앱에 둔다.
"""

from __future__ import annotations

from django.conf import settings
from django.db import models
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.ids import new_ulid
from sandcorp_kit.core.models import TenantScoped


class Paste(TenantScoped):
    """직원이 붙여넣은 글 한 묶음(원문 그대로)과 그것을 받은 흐름."""

    id = models.CharField(primary_key=True, max_length=26, default=new_ulid, editable=False)
    flow = models.CharField(max_length=32, blank=True)
    text = models.TextField()
    pasted_at = models.DateTimeField(default=now)
    pasted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta:
        ordering = ("-pasted_at",)

    def __str__(self) -> str:
        return self.id


class Message(TenantScoped):
    """붙여넣은 묶음 속 한 건과 그 확인 단계(앱 단계 상태)."""

    class State(models.TextChoices):
        PENDING = "pending", "확인 전"
        HELD = "held", "보류"
        CONFIRMED = "confirmed", "확인됨"
        SKIPPED = "skipped", "버림"

    OPEN = (State.PENDING, State.HELD)  # 확인할 건에 남는 단계

    id = models.CharField(primary_key=True, max_length=26, default=new_ulid, editable=False)
    paste = models.ForeignKey(Paste, on_delete=models.PROTECT, related_name="messages")
    position = models.PositiveIntegerField()
    text = models.TextField()
    state = models.CharField(max_length=16, choices=State.choices, default=State.PENDING)
    # 흐름이 만든 초안. 틀이 읽는 칸: sender·at·kind·text·warnings·handoffs.
    draft = models.JSONField(default=dict)
    ai = models.JSONField(default=dict, blank=True)  # AI 후보 — 흐름이 정한 모양
    decided_at = models.DateTimeField(null=True, blank=True)
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta:
        ordering = ("paste__pasted_at", "position")
        constraints = [  # noqa: RUF012 — Django Meta
            models.UniqueConstraint(fields=["paste", "position"], name="intake_message_position")
        ]

    def __str__(self) -> str:
        return f"{self.paste_id}#{self.position}"


class LedgerEntry(TenantScoped):
    """원장 한 줄: 언제 누가 무엇을 했나."""

    class Action(models.TextChoices):
        PASTED = "pasted", "붙여넣음"
        CONFIRMED = "confirmed", "확인됨"
        SKIPPED = "skipped", "버림"
        HELD = "held", "보류"
        RESTORED = "restored", "되살림"
        AI_SUGGESTED = "ai_suggested", "AI 후보"
        AI_LIMITED = "ai_limited", "AI 한도 넘음"
        WRITE_DONE = "write_done", "엑셀 씀"
        WRITE_FAILED = "write_failed", "엑셀 쓰기 실패"
        WRITE_MISMATCH = "write_mismatch", "엑셀 불일치"
        WRITE_RESENT = "write_resent", "엑셀 다시 보냄"
        WRITE_MANUAL = "write_manual", "엑셀에 직접 넣음"
        GROUPED = "grouped", "출력 묶음 정함"
        PRINTED = "printed", "출력"
        DRIVER = "driver", "기사 정함"

    at = models.DateTimeField(default=now)
    action = models.CharField(max_length=32, choices=Action.choices)
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    paste = models.ForeignKey(
        Paste, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    message = models.ForeignKey(
        Message, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    data = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ("at", "id")
        indexes = [models.Index(fields=["tenant", "action", "at"])]  # noqa: RUF012 — Django Meta

    def __str__(self) -> str:
        return f"{self.at:%Y-%m-%d %H:%M} {self.action}"


class Handoff(TenantScoped):
    """넘길 일: 확인 때 흐름이 다른 팀에 넘기라고 한 것."""

    message = models.ForeignKey(Message, on_delete=models.PROTECT, related_name="handoffs")
    at = models.DateTimeField(default=now)
    to = models.CharField(max_length=32)
    customer = models.CharField(max_length=100, blank=True)
    text = models.TextField()
    reason = models.CharField(max_length=500)
    done_at = models.DateTimeField(null=True, blank=True)  # 처리함 표시
    done_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    HELD = "보류"  # 확인할 건에서 보류한 건의 넘길 곳

    class Meta:
        ordering = ("-at", "-id")

    def __str__(self) -> str:
        return f"{self.to}: {self.reason}"


class PrintMark(TenantScoped):
    """출력 표시: 항목 id 별 고른 출력 묶음·기사, 마지막 출력 시각, 출력 뒤 바뀐 내용."""

    item_id = models.CharField(max_length=64)
    group = models.CharField(max_length=16, blank=True)
    driver = models.CharField(max_length=40, blank=True)
    printed_at = models.DateTimeField(null=True, blank=True)
    changed = models.CharField(max_length=200, blank=True)

    class Meta:
        constraints = [  # noqa: RUF012 — Django Meta
            models.UniqueConstraint(fields=["tenant", "item_id"], name="intake_print_mark_item")
        ]

    def __str__(self) -> str:
        return f"{self.item_id} {self.group}"


class Printout(TenantScoped):
    """출력 한 번: 날짜·묶음별, 그때 실린 줄을 그대로 남긴다."""

    flow = models.CharField(max_length=32, blank=True)
    day = models.DateField()
    group = models.CharField(max_length=16)
    at = models.DateTimeField(default=now)
    by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    rows = models.JSONField(default=list)

    class Meta:
        ordering = ("-at", "-id")

    def __str__(self) -> str:
        return f"{self.day} {self.group} {self.at:%H:%M}"


class FlowSettings(TenantScoped):
    """테넌트의 흐름 설정. 흐름·AI 는 운영자 화면, Slack 채널은 관리자 「흐름 설정」."""

    flow = models.CharField(max_length=32, blank=True)
    enabled = models.BooleanField(default=True)
    ai_enabled = models.BooleanField(default=True)
    # AI가 하지 않는 일 — 후보를 내지 않는 칸(흐름이 정한 칸 이름 목록).
    ai_skip = models.JSONField(default=list, blank=True)
    # Slack 알림 채널(관리자 「흐름 설정」). 이름은 고를 때 본 그대로 — 목록을 못 읽어도 보인다.
    slack_channel_id = models.CharField(max_length=32, blank=True)
    slack_channel_name = models.CharField(max_length=80, blank=True)
    slack_admin_channel_id = models.CharField(max_length=32, blank=True)
    slack_admin_channel_name = models.CharField(max_length=80, blank=True)

    class Meta:
        constraints = [  # noqa: RUF012 — Django Meta
            models.UniqueConstraint(fields=["tenant"], name="intake_flow_settings_tenant")
        ]

    def __str__(self) -> str:
        return f"{self.tenant_id} 흐름 설정"

    @classmethod
    def current(cls) -> FlowSettings:
        return cls.objects.first() or cls()
