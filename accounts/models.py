"""직원 초대. 멤버십(키트 `Membership`)은 초대를 받아들일 때 만든다."""

from __future__ import annotations

from datetime import datetime, timedelta

from django.conf import settings
from django.db import models
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.models import TenantScoped


class Invite(TenantScoped):
    class Role(models.TextChoices):
        OWNER = "owner", "소유자"
        ADMIN = "admin", "관리자"
        STAFF = "staff", "직원"

    email = models.EmailField()
    role = models.CharField(max_length=16, choices=Role.choices, default=Role.STAFF)
    invited_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    created_at = models.DateTimeField(default=now)
    accepted_at = models.DateTimeField(null=True, blank=True)
    accepted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    canceled_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [  # noqa: RUF012 — Django Meta
            models.UniqueConstraint(
                fields=["tenant", "email"],
                condition=models.Q(accepted_at__isnull=True, canceled_at__isnull=True),
                name="accounts_invite_open_unique",
            )
        ]

    @property
    def expired(self) -> bool:
        """보낸 지(`created_at`, 다시 보내면 새로 잼) `AX_INVITE_DAYS` 일이 지났다."""
        return self.created_at <= expiry_cutoff()

    def __str__(self) -> str:
        return f"{self.tenant_id}:{self.email}"


def expiry_cutoff() -> datetime:
    """이 시각 이전에 보낸(`created_at`) 초대는 만료다."""
    return now() - timedelta(days=settings.AX_INVITE_DAYS)
