"""확인함의 일: 붙여넣기 받기 → 원장, 붙여넣은 글 → 초안."""

from __future__ import annotations

from django.contrib.auth.models import AbstractBaseUser
from django.db import transaction
from django.utils import timezone

from orders import parser, reference
from orders.models import LedgerEntry, Paste


@transaction.atomic
def receive_paste(text: str, by: AbstractBaseUser) -> Paste:
    paste = Paste.objects.create(text=text, pasted_by_id=by.pk)
    LedgerEntry.objects.create(
        at=paste.pasted_at,
        action=LedgerEntry.Action.PASTED,
        actor_id=by.pk,
        paste=paste,
        data={"chars": len(text)},
    )
    return paste


def drafts(paste: Paste) -> list[parser.Draft]:
    """붙여넣은 글을 메시지별로 나눠 문맥 테넌트의 기준 자료로 초안을 만든다."""
    ref = reference.current()
    today = timezone.localdate(paste.pasted_at).isoformat()
    return [parser.parse(ref, part, today=today) for part in parser.split_paste(paste.text)]
