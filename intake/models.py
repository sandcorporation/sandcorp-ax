"""확인할 건 틀의 모델. 모두 `TenantScoped` — 기본 매니저가 문맥 테넌트로 거른다.

원장(`LedgerEntry`)은 기록하는 곳이다. 정본은 고객사의 기존 도구(엑셀)다. 흐름마다 다른 값
(초안 칸·확인 결과)은 JSON 으로 담고, 흐름 고유의 표는 흐름 앱에 둔다.
"""

from __future__ import annotations

from collections.abc import Iterable

from django.conf import settings
from django.db import models
from django.db.models import QuerySet
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.ids import new_ulid
from sandcorp_kit.core.models import TenantScoped


class Paste(TenantScoped):
    """받은 글 한 묶음(원문 그대로)과 그것을 받은 흐름 — 직원이 붙여넣었거나 메일로 왔다."""

    class Source(models.TextChoices):
        PASTE = "paste", "붙여넣기"
        MAIL = "mail", "메일"

    id = models.CharField(primary_key=True, max_length=26, default=new_ulid, editable=False)
    flow = models.CharField(max_length=32, blank=True)
    source = models.CharField(max_length=8, choices=Source.choices, default=Source.PASTE)
    text = models.TextField()
    pasted_at = models.DateTimeField(default=now)
    # 붙여넣은 직원. 메일로 받은 건은 빈 값.
    pasted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+"
    )
    # 받을 때의 DB 업무 정의(`FlowDef.spec()`). 고친 정의는 그 뒤 받는 건부터 — 코드 업무면 빈 값.
    spec = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ("-pasted_at",)

    def __str__(self) -> str:
        return self.id


class MailHead(TenantScoped):
    """메일로 받은 건(`Paste` 1:1)의 받은 메일 머리. 같은 메일은 (테넌트, `dedupe`)가 한 번만.

    `dedupe` 는 `Message-ID`, 없으면 (From·Date·제목·본문)의 해시다. `previous` 는 고객 재답장이
    이은 바로 앞 건(`In-Reply-To`·`References` 가 가리키는 받은 메일 가운데 가장 새것).
    연결 메일함으로 받은 메일(`route=mailbox`)은 연결·공급자 메시지 id·스레드 id 를 더 남기고,
    (테넌트, 연결, 공급자 메시지 id)도 한 번만이다.
    """

    class Route(models.TextChoices):
        FORWARD = "forward", "전달"
        MAILBOX = "mailbox", "메일함"

    paste = models.OneToOneField(Paste, on_delete=models.PROTECT, related_name="mail")
    dedupe = models.CharField(max_length=64)
    message_id = models.CharField(max_length=300, blank=True, db_index=True)
    sender = models.CharField(max_length=320)
    sender_name = models.CharField(max_length=200, blank=True)
    sender_hash = models.CharField(max_length=64)
    to = models.JSONField(default=list)
    subject = models.CharField(max_length=998, blank=True)
    date = models.DateTimeField(null=True, blank=True)
    in_reply_to = models.CharField(max_length=998, blank=True)
    references = models.TextField(blank=True)
    manual = models.BooleanField(default=False)  # 직원이 손으로 전달 — 고객 칸 빈 채
    received_at = models.DateTimeField(default=now, db_index=True)
    previous = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    route = models.CharField(max_length=8, choices=Route.choices, default=Route.FORWARD)
    connection_id = models.CharField(max_length=26, blank=True)  # 키트 `MailConnection`
    provider_id = models.CharField(max_length=255, blank=True)
    thread_id = models.CharField(max_length=255, blank=True)

    class Meta:
        constraints = [  # noqa: RUF012 — Django Meta
            models.UniqueConstraint(fields=["tenant", "dedupe"], name="intake_mail_head_dedupe"),
            models.UniqueConstraint(
                fields=["tenant", "connection_id", "provider_id"],
                condition=~models.Q(provider_id=""),
                name="intake_mail_head_provider",
            ),
        ]
        indexes = [models.Index(fields=["tenant", "sender_hash", "received_at"])]  # noqa: RUF012

    def __str__(self) -> str:
        return f"{self.sender} {self.subject}"


class Message(TenantScoped):
    """붙여넣은 묶음 속 한 건과 그 확인 단계(앱 단계 상태)."""

    class State(models.TextChoices):
        PENDING = "pending", "확인 전"
        HELD = "held", "보류"
        CONFIRMED = "confirmed", "확인됨"
        SKIPPED = "skipped", "버림"

    OPEN = (State.PENDING, State.HELD)  # 확인할 건에 남는 단계

    class Reading(models.TextChoices):
        """접수 때 일감으로 읽는 업무의 읽기 상태. 빈 값은 접수하면서 초안을 낸 건."""

        CASE = "case", "읽는 중"
        ITEMS = "items", "품목 읽는 중"
        DONE = "read", "읽음"
        FAILED = "failed", "실패"
        MANUAL = "manual", "손으로"

    BUSY = (Reading.CASE, Reading.ITEMS)  # 카드를 잠근다. 늦게 온 답은 이 상태일 때만 반영한다

    id = models.CharField(primary_key=True, max_length=26, default=new_ulid, editable=False)
    paste = models.ForeignKey(Paste, on_delete=models.PROTECT, related_name="messages")
    position = models.PositiveIntegerField()
    text = models.TextField()
    state = models.CharField(max_length=16, choices=State.choices, default=State.PENDING)
    # 흐름이 만든 초안. 틀이 읽는 칸: sender·at·kind·text·warnings·handoffs.
    draft = models.JSONField(default=dict)
    ai = models.JSONField(default=dict, blank=True)  # AI 후보 — 흐름이 정한 모양
    # 초안에서 정해진 거래처(`Flow.customer_code`). 장부 키라 외래 키가 아니고 보관 기한에도 남는다.
    customer_code = models.CharField(max_length=32, blank=True)
    decided_at = models.DateTimeField(null=True, blank=True)
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    reading = models.CharField(max_length=8, choices=Reading.choices, blank=True, db_default="")
    reading_why = models.CharField(max_length=200, blank=True, db_default="")  # 화면에 그대로
    # 이 건을 낸 건 읽기: {"run": AI 실행, "index": 몇 번째 건}. 원문은 담지 않는다.
    read_from = models.JSONField(null=True, blank=True)

    class Meta:
        ordering = ("paste__pasted_at", "position")
        constraints = [  # noqa: RUF012 — Django Meta
            models.UniqueConstraint(fields=["paste", "position"], name="intake_message_position")
        ]
        indexes = [models.Index(fields=["tenant", "customer_code"])]  # noqa: RUF012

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
        REPLY_RESENT = "reply_resent", "답장 다시 보냄"
        REPLY_MARKED = "reply_marked", "답장 직접 보냄 표시"
        GROUPED = "grouped", "출력 묶음 정함"
        PRINTED = "printed", "출력"
        DRIVER = "driver", "기사 정함"
        PROPOSAL_MADE = "proposal_made", "거래처 제안"
        PROPOSAL_MOVED = "proposal_moved", "거래처 제안 처리"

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
    customer_code = models.CharField(max_length=32, blank=True)
    text = models.TextField()
    reason = models.CharField(max_length=500)
    done_at = models.DateTimeField(null=True, blank=True)  # 처리함 표시
    done_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    HELD = "보류"  # 확인할 건에서 보류한 건의 넘길 곳
    ACK = "접수 확인"  # 넘길 일 목록에 보이지 않는 넘길 곳

    class Meta:
        ordering = ("-at", "-id")
        indexes = [models.Index(fields=["tenant", "customer_code"])]  # noqa: RUF012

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
    """테넌트×업무 설정. 켜기·AI 는 운영자 화면.

    업무 끄기 정본은 `enabled`. 줄이 없는 코드 업무는 켜짐(기본값),
    DB 업무는 저장 때 꺼짐 줄을 만든다.
    """

    flow = models.CharField(max_length=32)
    enabled = models.BooleanField(default=True)
    ai_enabled = models.BooleanField(default=True)
    # AI가 하지 않는 일 — 후보를 내지 않는 칸(흐름이 정한 칸 이름 목록).
    ai_skip = models.JSONField(default=list, blank=True)
    # 메일 업무(관리자 「흐름 설정」): 고객사 문의 주소, 수동 전달을 받을 직원 주소 목록.
    inquiry_address = models.EmailField(blank=True)
    staff_addresses = models.JSONField(default=list, blank=True)
    # 지금 쓰는 메일 길: 정의가 허용한 것(`FlowDef.inlets`·`outlets`) 중 하나. 빈 값: 안 고름.
    mail_route = models.CharField(max_length=16, blank=True)
    reply_route = models.CharField(max_length=16, blank=True)
    # 메일 연결(`mailbox_link`): 받기 `mailbox`·보내기 `customer` 가 쓰는 연결 id, 받을 폴더,
    # 문의 주소가 To·Cc·Delivered-To 에 있는 메일만 받을지.
    mailbox_id = models.CharField(max_length=64, blank=True)
    mailbox_folder_id = models.CharField(max_length=255, blank=True)
    mailbox_folder_name = models.CharField(max_length=255, blank=True)
    mailbox_inquiry_only = models.BooleanField(default=True)

    class Meta:
        constraints = [  # noqa: RUF012 — Django Meta
            models.UniqueConstraint(fields=["tenant", "flow"], name="intake_flow_settings_flow")
        ]

    def __str__(self) -> str:
        return f"{self.tenant_id} {self.flow} 설정"

    @classmethod
    def current(cls, flow_key: str) -> FlowSettings:
        """문맥 테넌트의 그 업무 설정. 줄이 없으면 저장하지 않은 기본값."""
        return cls.objects.filter(flow=flow_key).first() or cls(flow=flow_key)

    @classmethod
    def using_mailbox(cls, connection_ids: Iterable[str]) -> QuerySet[FlowSettings]:
        """문맥 테넌트에서 그 메일 연결을 실제로 쓰는 업무 설정 — 받기 `mailbox` 또는 보내기
        `customer`. 그 길을 떠나도 `mailbox_id`·폴더는 남으니(#157) `mailbox_id` 만으로 고르지
        않는다."""
        return cls.objects.filter(
            models.Q(mail_route="mailbox") | models.Q(reply_route="customer"),
            mailbox_id__in=connection_ids,
        )


class FlowDef(TenantScoped):
    """DB 업무 정의(운영자만 만든다). `ConfigFlow` 가 이것을 읽는다. 키는 테넌트 안 유일."""

    class Source(models.TextChoices):
        PASTE = "paste", "붙여넣기"
        MAIL = "mail", "메일"

    class Target(models.TextChoices):
        EXCEL = "excel", "엑셀"
        MAIL_REPLY = "mail_reply", "메일 답장"

    key = models.CharField(max_length=32)
    name = models.CharField(max_length=80)
    source = models.CharField(max_length=8, choices=Source.choices)
    target = models.CharField(max_length=16, choices=Target.choices)
    # 관리자가 고를 수 있는 메일 길(`mailgate.service.InletKind`·`OutletKind` 값 목록).
    # 받는 곳·보내는 곳을 바꿔도 남는다 — 관리자 설정이 쓰는 길은 빼지 못한다.
    inlets = models.JSONField(default=list, blank=True)
    outlets = models.JSONField(default=list, blank=True)
    # 칸: [{"id": "f1", "name": 칸 이름, "type": short·long·list, "values": [값…]}]
    fields = models.JSONField(default=list)
    ai = models.TextField(blank=True)  # AI 지시
    created_at = models.DateTimeField(default=now)
    updated_at = models.DateTimeField(default=now)

    class Meta:
        ordering = ("created_at", "id")
        constraints = [  # noqa: RUF012 — Django Meta
            models.UniqueConstraint(fields=["tenant", "key"], name="intake_flow_def_key")
        ]

    def __str__(self) -> str:
        return f"{self.key} {self.name}"

    def spec(self) -> dict[str, object]:
        """`ConfigFlow` 이 읽는 값 — 받은 건(`Paste.spec`)에 그대로 남긴다."""
        return {
            "key": self.key,
            "name": self.name,
            "source": self.source,
            "target": self.target,
            "fields": self.fields,
            "ai": self.ai,
        }


class MailboxAlert(TenantScoped):
    """메일 연결이 `needs_reconnect` 에 든 때(키트 신호 `mailbox.connection.invalidated`) 하나.

    관리자 메일은 연결마다 하루 한 번 — `mailed` 가 참인 줄이 24시간 안에 있으면 보내지 않는다.
    """

    connection_id = models.CharField(max_length=26)
    reason = models.CharField(max_length=64, blank=True)
    at = models.DateTimeField(default=now)
    mailed = models.BooleanField(default=False)

    class Meta:
        indexes = [  # noqa: RUF012 — Django Meta
            models.Index(fields=["tenant", "connection_id", "at"], name="intake_mbx_alert_at")
        ]

    def __str__(self) -> str:
        return f"{self.connection_id} {self.reason}"


class MailboxPoll(TenantScoped):
    """연결 하나의 받기 조회 상태(`intake.mailbox_in`) — 반송(DSN)을 어디까지 봤나, 끊긴 기간.

    폴더 시작점은 키트 줄(`MailConnection.cursors`)에 있다. `dsn_at` 은 마지막으로 본 반송 메일의
    받은 시각, `dsn_seen` 은 그 시각에 본 공급자 id(같은 시각 메일을 두 번 판정하지 않게).
    `gap_days`·`gap_at` 은 시작점이 만료돼 7일까지만 메운 때 끊겨 있던 날 수와 그 시각.
    """

    connection_id = models.CharField(max_length=26)
    dsn_at = models.DateTimeField(null=True, blank=True)
    dsn_seen = models.JSONField(default=list, blank=True)
    gap_days = models.PositiveIntegerField(default=0)
    gap_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [  # noqa: RUF012 — Django Meta
            models.UniqueConstraint(fields=["tenant", "connection_id"], name="intake_mbx_poll")
        ]

    def __str__(self) -> str:
        return self.connection_id
