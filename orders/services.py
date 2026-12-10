"""확인함의 일: 붙여넣기 받기 → 원장."""

from __future__ import annotations

from django.contrib.auth.models import AbstractBaseUser
from django.db import transaction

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
