"""웹훅 재전송 막기, 가짜 서비스의 보낸 메일함(테넌트 밖), 받는 주소·걸러낸 메일(테넌트)."""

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


class FilteredMail(TenantScoped):
    """걸러낸 메일 한 통 — 시각·이유·보낸 이 해시만 남긴다(본문·주소 없음)."""

    flow = models.CharField(max_length=32)
    at = models.DateTimeField(default=now, db_index=True)
    reason = models.CharField(max_length=20)  # `mailgate.triage.Reason`
    sender_hash = models.CharField(max_length=64)

    class Meta:
        ordering = ("-at", "-id")

    def __str__(self) -> str:
        return f"{self.flow} {self.reason} {self.at:%m-%d %H:%M}"


class BlockedAddress(TenantScoped):
    """반송(hard)·수신 거부가 온 받는 이 주소 — 그 테넌트는 이 주소로 다시 보내지 않는다."""

    class Kind(models.TextChoices):
        BOUNCE = "bounce", "반송"
        COMPLAINT = "complaint", "수신 거부"

    address = models.CharField(max_length=320)  # 소문자
    kind = models.CharField(max_length=10, choices=Kind.choices)
    reason = models.CharField(max_length=500, blank=True)
    at = models.DateTimeField(default=now)

    class Meta:
        constraints = [  # noqa: RUF012 — Django Meta
            models.UniqueConstraint(fields=["tenant", "address"], name="mailgate_blocked_unique")
        ]

    def __str__(self) -> str:
        return f"{self.address} {self.kind}"


class FakeFault(models.Model):
    """가짜 서비스의 다음 보내기 `remaining` 번을 망가뜨린다(검토 환경 `fake_mail fail`).

    `rejected` 는 받지 않음, `unavailable` 은 닿지 못함, `crash` 는 보낸 뒤(보냄 결과 unknown)
    처리기가 끊긴 꼴이다.
    """

    class Kind(models.TextChoices):
        REJECTED = "rejected"
        UNAVAILABLE = "unavailable"
        CRASH = "crash"

    kind = models.CharField(max_length=12, choices=Kind.choices)
    remaining = models.PositiveIntegerField(default=1)

    def __str__(self) -> str:
        return f"{self.kind}×{self.remaining}"


class ForwardingConfirmation(TenantScoped):
    """받은 전달 확인 메일 — 코드와 링크만 남긴다(건 없음). `linked` 는 허용 도메인 링크일 때."""

    flow = models.CharField(max_length=32)
    at = models.DateTimeField(default=now)
    code = models.CharField(max_length=40, blank=True)
    link = models.CharField(max_length=2000, blank=True)
    linked = models.BooleanField(default=False)

    class Meta:
        ordering = ("-at", "-id")

    def __str__(self) -> str:
        return f"{self.flow} {self.code}"
