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


class LedgerEntry(TenantScoped):
    """원장 한 줄: 언제 누가 무엇을 했나."""

    class Action(models.TextChoices):
        PASTED = "pasted", "붙여넣음"
        CONFIRMED = "confirmed", "확인함"
        SKIPPED = "skipped", "주문 아님으로 넘김"
        AI_SUGGESTED = "ai_suggested", "AI 후보"
        AI_LIMITED = "ai_limited", "AI 한도 넘음"

    at = models.DateTimeField(default=now)
    action = models.CharField(max_length=32, choices=Action.choices)
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    paste = models.ForeignKey(
        Paste, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    data = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ("at", "id")
        indexes = [models.Index(fields=["tenant", "action", "at"])]  # noqa: RUF012 — Django Meta

    def __str__(self) -> str:
        return f"{self.at:%Y-%m-%d %H:%M} {self.action}"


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
