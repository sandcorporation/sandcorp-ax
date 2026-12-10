"""웹훅 재전송 막기와 가짜 서비스의 보낸 메일함(테넌트 밖, 서비스 단위)과 받는 주소(테넌트×업무)."""

from django.db import models
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.models import TenantScoped


class WebhookEvent(models.Model):
    """받은 웹훅 이벤트 id — 유일 제약이 다중 프로세스에서도 한 번만을 지킨다. 24시간 뒤 지운다."""

    event_id = models.CharField(max_length=200, unique=True)
    received_at = models.DateTimeField(db_index=True)

    def __str__(self) -> str:
        return self.event_id


class FakeSent(models.Model):
    """가짜 메일 서비스가 보낸 메일(검토 환경·시험). `state` 는 `lookup` 이 돌려주는 값이다."""

    class State(models.TextChoices):
        SENT = "sent"
        FAILED = "failed"
        UNKNOWN = "unknown"

    message_id = models.CharField(max_length=300, unique=True)
    sent_at = models.DateTimeField()
    from_name = models.CharField(max_length=200)
    from_addr = models.CharField(max_length=320)
    to = models.CharField(max_length=320)
    reply_to = models.CharField(max_length=320, blank=True)
    subject = models.CharField(max_length=998)
    text = models.TextField()
    headers = models.JSONField(default=dict)
    state = models.CharField(max_length=10, choices=State.choices, default=State.SENT)

    def __str__(self) -> str:
        return self.message_id


class InboundAddress(TenantScoped):
    """테넌트×업무의 받는 주소 `<slug>-<무작위 8자>@<도메인>`. 주소는 모든 테넌트 통틀어 유일."""

    flow = models.CharField(max_length=32)
    address = models.CharField(max_length=320, unique=True)
    issued_at = models.DateTimeField(default=now)
    retired_at = models.DateTimeField(null=True, blank=True)  # 다시 발급하면 옛 주소에 찍는다

    class Meta:
        ordering = ("-issued_at", "-id")

    def __str__(self) -> str:
        return self.address
