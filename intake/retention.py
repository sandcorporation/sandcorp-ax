"""받은 메일·보낸 답장 보관 기한 — 지난 것의 본문·주소를 비운다(문맥 테넌트).

남기는 것: 건(`Paste`·`Message` 줄과 단계·시각), 원장(`LedgerEntry`), 받은 메일 머리의 보낸 이
해시·중복 키·시각, 답장 쓰기의 상태·시각·판 번호. 걸러낸 줄은 7일, 전달 확인 메일은 보관
기한이 지나면 줄째 지운다. 주기 작업은 `intake.jobs.mail_retention`.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timedelta

from django.db import transaction
from django.db.models import Q
from django.db.models.functions import Coalesce
from sandcorp_kit.core.clock import now

from connector.models import ReplyMail, Write
from intake.mail_settings import KEEP_DAYS
from intake.models import MailHead, Message, Paste
from mailgate.inbound import RECENT
from mailgate.models import FilteredMail, ForwardingConfirmation

KEEP = timedelta(days=KEEP_DAYS)
# 아직 보내는 중인 답장은 처리기가 받는 이·본문을 읽는다 — 끝난 뒤에 비운다.
IN_FLIGHT = (Write.Status.WAITING, Write.Status.SENDING)
# 초안에서 남기는 칸(본문·고객 칸이 아닌 것).
DRAFT_KEEP = ("at", "kind")


@dataclass(frozen=True, slots=True)
class Purged:
    pastes: int
    heads: int
    replies: int
    filtered: int
    confirmations: int

    def as_dict(self) -> dict[str, int]:
        return asdict(self)


def purge() -> Purged:
    """보관 기한이 지난 것을 비운다. 다시 돌아도 같은 결과(이미 빈 줄은 건너뛴다)."""
    at = now()
    cutoff = at - KEEP
    with transaction.atomic():
        pastes = _pastes(cutoff)
        heads = (
            MailHead.objects.filter(received_at__lt=cutoff)
            .exclude(sender="", to=[], subject="", message_id="")
            .update(
                message_id="", sender="", sender_name="", to=[], subject="",
                in_reply_to="", references="",
            )
        )  # fmt: skip
        replies = (
            ReplyMail.objects.annotate(since=Coalesce("sent_at", "write__updated_at"))
            .filter(since__lt=cutoff)
            .exclude(write__status__in=IN_FLIGHT)
            .exclude(to="", subject="", text="", reason="")
            .update(to="", subject="", text="", reason="")
        )
        filtered, _ = FilteredMail.objects.filter(at__lt=at - RECENT).delete()
        confirmations, _ = ForwardingConfirmation.objects.filter(at__lt=cutoff).delete()
    return Purged(pastes, heads, replies, filtered, confirmations)


def _pastes(cutoff: datetime) -> int:
    """메일로 받은 건의 원문과 건마다의 원문·초안 본문·AI 후보."""
    old = Paste.objects.filter(source=Paste.Source.MAIL, pasted_at__lt=cutoff)
    messages = Message.objects.filter(paste__in=old).filter(
        ~Q(text="") | ~Q(ai={}) | Q(draft__has_key="text")
    )
    for m in messages.only("pk", "draft"):
        draft = {k: m.draft[k] for k in DRAFT_KEEP if k in m.draft}
        Message.objects.filter(pk=m.pk).update(text="", draft=draft, ai={})
    return old.exclude(text="").update(text="")
