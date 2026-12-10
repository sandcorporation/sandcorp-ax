"""테넌트의 Slack 알림 채널. 연결(설치 줄·토큰)은 키트 `kit_slack` 이 갖는다.

채널은 연결과 따로 둔다 — 토큰이 무효가 되거나 앱이 지워져도 남고, 같은 워크스페이스로 다시
연결하면 그대로 쓰인다. 연결 끊기만 비운다.
"""

from __future__ import annotations

from django.conf import settings
from django.db import models
from sandcorp_kit.core.models import TenantScoped


class SlackChannels(TenantScoped):
    # 이름은 고를 때 본 그대로 — 목록을 못 읽어도 보인다.
    work_channel_id = models.CharField(max_length=32, blank=True)
    work_channel_name = models.CharField(max_length=80, blank=True)
    admin_channel_id = models.CharField(max_length=32, blank=True)
    admin_channel_name = models.CharField(max_length=80, blank=True)
    # 마지막으로 연결을 끝낸 사람(AX 계정).
    connected_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta:
        constraints = [  # noqa: RUF012 — Django Meta
            models.UniqueConstraint(fields=["tenant"], name="ax_slack_channels_tenant")
        ]

    def __str__(self) -> str:
        return f"{self.tenant_id} Slack 채널"

    @classmethod
    def current(cls) -> SlackChannels:
        return cls.objects.first() or cls()


class CardDrop(TenantScoped):
    """2시간 넘게 못 보낸 카드 알림(게시·다시 그리기)을 버린 기록 — 운영자 화면이 센다."""

    at = models.DateTimeField()
    card_id = models.CharField(max_length=26)
    topic = models.CharField(max_length=64)

    class Meta:
        indexes = [models.Index(fields=["tenant", "at"], name="ax_slack_drop_at")]  # noqa: RUF012

    def __str__(self) -> str:
        return f"{self.topic}:{self.card_id}"


class AlreadyShown(TenantScoped):
    """이미 결정된 건에 Slack 단추가 눌렸다 — 그 결정(상태·시각)이 그대로인 동안 카드는
    「이미 <상태>(이름)」으로 그린다. 상태가 바뀌면(되살림·다시 보류) 보통 꼴로 돌아간다."""

    message_id = models.CharField(max_length=26)
    state = models.CharField(max_length=16)
    at = models.DateTimeField(null=True)

    class Meta:
        constraints = [  # noqa: RUF012 — Django Meta
            models.UniqueConstraint(
                fields=["tenant", "message_id"], name="ax_slack_already_message"
            )
        ]

    def __str__(self) -> str:
        return f"{self.message_id}:{self.state}"
