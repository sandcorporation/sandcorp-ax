"""새 거래처 제안(명세 #215 7절). 상태는 `proposals.services.apply` 로만 바뀐다."""

from __future__ import annotations

from django.db import models
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.ids import new_ulid
from sandcorp_kit.core.models import TenantScoped

from proposals.transitions import OPEN, State


class CustomerProposal(TenantScoped):
    """모르는 거래처 하나에 대한 제안. 같은 손님의 건 여럿이 하나에 묶인다(`ProposalMessage`).

    거래처 쓰기는 제안이 `job` 을 직접 들고, 상태 정본은 제안이다(`connector.Write` 를 만들지
    않는다).
    """

    class Branch(models.TextChoices):
        SAME = "same", "같음"
        NEW = "new", "새 거래처"

    id = models.CharField(primary_key=True, max_length=26, default=new_ulid, editable=False)
    name_key = models.CharField(max_length=100)  # 정규화 이름
    phone = models.CharField(max_length=32, blank=True)  # 숫자만
    branch = models.CharField(max_length=8, choices=Branch.choices, default=Branch.NEW)
    candidates = models.JSONField(default=list, blank=True)  # 같음 후보
    evidence = models.JSONField(default=list, blank=True)  # 근거 문장
    draft = models.JSONField(default=dict, blank=True)  # 등록 초안 칸. `code` 는 제안한 코드
    # 장부에서 기다리는 거래처 코드. 맞춤 끝·반영됨이면 이 제안의 거래처 코드다.
    waiting_code = models.CharField(max_length=64, blank=True)
    state = models.CharField(
        max_length=16, choices=[(s.value, s.label) for s in State], default=State.PROPOSED
    )
    stop_reason = models.CharField(
        max_length=500, blank=True
    )  # `transitions.STOP_LABELS` 나 실패 글
    job = models.ForeignKey(
        "connector.Job", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    deadline = models.DateTimeField(null=True, blank=True)  # 사본 대기 시한
    created_at = models.DateTimeField(default=now)
    updated_at = models.DateTimeField(default=now)

    class Meta:
        ordering = ("-created_at", "-id")
        constraints = [  # noqa: RUF012 — Django Meta
            models.UniqueConstraint(
                fields=["tenant", "waiting_code"],
                condition=models.Q(state__in=[s.value for s in OPEN]) & ~models.Q(waiting_code=""),
                name="proposals_open_waiting_code",
            )
        ]
        indexes = [models.Index(fields=["tenant", "state"])]  # noqa: RUF012 — Django Meta

    def __str__(self) -> str:
        return f"{self.name_key}:{self.state}"


class ProposalMessage(TenantScoped):
    """제안에 묶인 건(주문). 건 하나는 제안 하나에만 묶인다."""

    proposal = models.ForeignKey(CustomerProposal, on_delete=models.CASCADE, related_name="links")
    message = models.ForeignKey("intake.Message", on_delete=models.PROTECT, related_name="+")

    class Meta:
        constraints = [  # noqa: RUF012 — Django Meta
            models.UniqueConstraint(fields=["message"], name="proposals_message_once")
        ]

    def __str__(self) -> str:
        return f"{self.proposal_id}:{self.message_id}"
