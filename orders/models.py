"""확인함의 업무 모델. 모두 `TenantScoped` — 기본 매니저가 문맥 테넌트로 거른다.

원장(`LedgerEntry`)은 기록하는 곳이다. 정본은 고객사의 기존 도구(주문운영 쪽 엑셀)다.
"""

from __future__ import annotations

from django.conf import settings
from django.db import models
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.ids import new_ulid
from sandcorp_kit.core.models import TenantScoped


class Paste(TenantScoped):
    """직원이 붙여넣은 글 한 묶음(원문 그대로)."""

    id = models.CharField(primary_key=True, max_length=26, default=new_ulid, editable=False)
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
        CONFIRMED = "confirmed", "확인함"
        SKIPPED = "skipped", "버림"

    OPEN = (State.PENDING, State.HELD)  # 확인함에 남는 단계

    id = models.CharField(primary_key=True, max_length=26, default=new_ulid, editable=False)
    paste = models.ForeignKey(Paste, on_delete=models.PROTECT, related_name="messages")
    position = models.PositiveIntegerField()
    text = models.TextField()
    state = models.CharField(max_length=16, choices=State.choices, default=State.PENDING)
    draft = models.JSONField(default=dict)
    # AI 후보 — 파서가 비운 칸만.
    # {"customer": [코드], "lines": {"<줄>": {"code": [코드], "qty": 수}}}
    ai = models.JSONField(default=dict, blank=True)
    decided_at = models.DateTimeField(null=True, blank=True)
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta:
        ordering = ("paste__pasted_at", "position")
        constraints = [  # noqa: RUF012 — Django Meta
            models.UniqueConstraint(fields=["paste", "position"], name="orders_message_position")
        ]

    def __str__(self) -> str:
        return f"{self.paste_id}#{self.position}"


class OrderLine(TenantScoped):
    """확인한 주문의 품목 줄 하나. id 는 주문운영 쪽 엑셀 원장 id 칸에 쓰는 값이다."""

    class Status(models.TextChoices):
        ACTIVE = "정상", "정상"
        CANCELLED = "취소", "취소"

    id = models.CharField(primary_key=True, max_length=26, default=new_ulid, editable=False)
    message = models.ForeignKey(Message, on_delete=models.PROTECT, related_name="order_lines")
    received_on = models.DateField()
    at = models.CharField(max_length=16, blank=True)
    source = models.CharField(max_length=16)
    by = models.CharField(max_length=100, blank=True)
    customer_code = models.CharField(max_length=32)
    customer_name = models.CharField(max_length=100)
    item_raw = models.CharField(max_length=500, blank=True)
    code = models.CharField(max_length=32)
    qty = models.DecimalField(max_digits=12, decimal_places=3)
    unit = models.CharField(max_length=16)
    price = models.PositiveIntegerField(null=True, blank=True)
    delivery_on = models.DateField(null=True, blank=True)
    status = models.CharField(max_length=8, choices=Status.choices, default=Status.ACTIVE)
    note = models.CharField(max_length=500, blank=True)
    asked = models.CharField(max_length=1000, blank=True)
    printed = models.BooleanField(default=False)
    alert = models.CharField(max_length=200, blank=True)

    class Meta:
        ordering = ("received_on", "id")

    def __str__(self) -> str:
        return self.id


class LedgerEntry(TenantScoped):
    """원장 한 줄: 언제 누가 무엇을 했나."""

    class Action(models.TextChoices):
        PASTED = "pasted", "붙여넣음"
        CONFIRMED = "confirmed", "확인함"
        SKIPPED = "skipped", "버림"
        HELD = "held", "보류"
        RESTORED = "restored", "되살림"
        AI_SUGGESTED = "ai_suggested", "AI 후보"
        AI_LIMITED = "ai_limited", "AI 한도 넘음"
        EXCEL_DONE = "excel_done", "엑셀 씀"
        EXCEL_FAILED = "excel_failed", "엑셀 쓰기 실패"
        EXCEL_MISMATCH = "excel_mismatch", "엑셀 불일치"
        EXCEL_RESENT = "excel_resent", "엑셀 다시 보냄"
        EXCEL_MANUAL = "excel_manual", "엑셀에 직접 넣음"
        ROUND_SET = "round_set", "회차 정함"
        DISPATCH_PRINTED = "dispatch_printed", "배차표 출력"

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


class DispatchMark(TenantScoped):
    """배차 표시: 줄 id(엑셀 원장 id 또는 확인 주문 id)별 고른 회차와 마지막 출력 시각."""

    class Round(models.TextChoices):
        AM = "오전", "오전"
        PM = "오후", "오후"

    line_id = models.CharField(max_length=64)
    round = models.CharField(max_length=4, choices=Round.choices, blank=True)
    printed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [  # noqa: RUF012 — Django Meta
            models.UniqueConstraint(fields=["tenant", "line_id"], name="orders_dispatch_mark_line")
        ]

    def __str__(self) -> str:
        return f"{self.line_id} {self.round}"


class Printout(TenantScoped):
    """배차표 한 번 출력: 배송일·회차별, 그때 실린 줄을 그대로 남긴다."""

    day = models.DateField()
    round = models.CharField(max_length=4, choices=DispatchMark.Round.choices)
    at = models.DateTimeField(default=now)
    by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    rows = models.JSONField(default=list)

    class Meta:
        ordering = ("-at", "-id")

    def __str__(self) -> str:
        return f"{self.day} {self.round} {self.at:%H:%M}"


class UnitMemory(TenantScoped):
    """환산 기억: 거래처·품목·말 단위 → 사람이 정한 단위와 배수(확인 때 해석기가 남긴다)."""

    key = models.CharField(max_length=200)
    unit = models.CharField(max_length=16)
    ratio = models.FloatField()

    class Meta:
        constraints = [  # noqa: RUF012 — Django Meta
            models.UniqueConstraint(fields=["tenant", "key"], name="orders_unitmemory_key")
        ]

    def __str__(self) -> str:
        return self.key


class Handoff(TenantScoped):
    """넘길 일: 확인 때 해석기가 다른 팀(경리·상담팀·배차 등)에 넘기라고 한 것."""

    message = models.ForeignKey(Message, on_delete=models.PROTECT, related_name="handoffs")
    at = models.DateTimeField(default=now)
    to = models.CharField(max_length=32)
    customer = models.CharField(max_length=100, blank=True)
    text = models.TextField()
    reason = models.CharField(max_length=500)

    class Meta:
        ordering = ("-at", "-id")

    def __str__(self) -> str:
        return f"{self.to}: {self.reason}"


# ── 기준 자료: 해석기가 쓰는 테넌트별 거래처·품목·애매한 말 ─────────────────────────────


class Customer(TenantScoped):
    code = models.CharField(max_length=32)
    name = models.CharField(max_length=100)
    kind = models.CharField(max_length=32, blank=True)
    village = models.CharField(max_length=100, blank=True)
    contact = models.CharField(max_length=100, blank=True)
    phone = models.CharField(max_length=32, blank=True)
    sales = models.CharField(max_length=100, blank=True)

    class Meta:
        ordering = ("code",)
        constraints = [  # noqa: RUF012 — Django Meta
            models.UniqueConstraint(fields=["tenant", "code"], name="orders_customer_code")
        ]

    def __str__(self) -> str:
        return f"{self.code} {self.name}"


class Product(TenantScoped):
    code = models.CharField(max_length=32)
    name = models.CharField(max_length=200)
    spec = models.CharField(max_length=100, blank=True)
    unit = models.CharField(max_length=16)
    price = models.PositiveIntegerField(null=True, blank=True)
    aliases = models.JSONField(default=list, blank=True)
    pack_per = models.PositiveIntegerField(null=True, blank=True)
    pack_piece = models.CharField(max_length=16, blank=True)

    class Meta:
        ordering = ("code",)
        constraints = [  # noqa: RUF012 — Django Meta
            models.UniqueConstraint(fields=["tenant", "code"], name="orders_product_code")
        ]

    def __str__(self) -> str:
        return f"{self.code} {self.name}"


class VagueWord(TenantScoped):
    """하나로 정할 수 없는 말(정규식)과 그 까닭."""

    position = models.PositiveIntegerField(default=0)
    pattern = models.CharField(max_length=200)
    candidates = models.JSONField(default=list, blank=True)
    why = models.CharField(max_length=200)

    class Meta:
        ordering = ("position", "id")

    def __str__(self) -> str:
        return self.pattern


class FlowSettings(TenantScoped):
    """테넌트의 흐름 설정(관리 화면에서 바꾼다). 없으면 기본값."""

    class Field(models.TextChoices):
        CUSTOMER = "customer", "거래처"
        ITEM = "item", "품목"
        QTY = "qty", "수량"

    enabled = models.BooleanField(default=True)
    ai_enabled = models.BooleanField(default=True)
    # AI가 하지 않는 일 — 후보를 내지 않는 칸(Field 값 목록).
    ai_skip = models.JSONField(default=list, blank=True)

    class Meta:
        constraints = [  # noqa: RUF012 — Django Meta
            models.UniqueConstraint(fields=["tenant"], name="orders_flow_settings_tenant")
        ]

    def __str__(self) -> str:
        return f"{self.tenant_id} 흐름 설정"

    @classmethod
    def current(cls) -> FlowSettings:
        return cls.objects.first() or cls()
