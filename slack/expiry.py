"""카드 알림은 2시간 지나면 버린다(dead 아님) — 버린 수만 `CardDrop` 에 남는다(시나리오 13).

kit 의 카드 게시(`slack.card.post`)·다시 그리기(`slack.card.draw`) 처리기를 감싼다. 처리할 때 줄이
쌓인 지 2시간이 지났으면 Slack 을 부르지 않고 버린 기록만 남긴 채 줄을 끝낸다. 2시간 안의 재시도는
kit 간격표 그대로다. 게시를 버렸거나 포기한 카드(올리지 못한 채 게시 줄이 끝남)의 다시 그리기도
버린다 — kit 는 그런 줄을 게시를 기다리며 계속 미룬다.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from sandcorp_kit.core import outbox
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.models import Outbox
from sandcorp_kit.core.outbox import Handler, Seen
from sandcorp_kit.slack import interaction, posting
from sandcorp_kit.slack.models import SlackCard

from slack.models import CardDrop

MAX_AGE = timedelta(hours=2)
TOPICS = (posting.TOPIC_POST, interaction.TOPIC_DRAW)
LIVE = (Outbox.Status.PENDING, Outbox.Status.SENDING)


def _orphan_draw(row: Outbox) -> bool:
    """다시 그리기 줄인데 그 카드가 올라가지 못한 채 게시 줄이 끝났다."""
    if row.topic != interaction.TOPIC_DRAW:
        return False
    card_id = str(row.payload.get("card_id", ""))
    if SlackCard.objects.filter(pk=card_id, ts__isnull=False).exists():
        return False
    return not Outbox.objects.filter(
        topic=posting.TOPIC_POST, idempotency_key=posting.post_key(card_id), status__in=LIVE
    ).exists()


class Expiring:
    """kit 처리기 하나를 감싼다 — 2시간 지난 줄은 버리고, 아니면 그대로 넘긴다."""

    def __init__(self, inner: Handler) -> None:
        self.inner = inner

    def send(self, row: Outbox) -> None:
        if now() - row.created_at > MAX_AGE or _orphan_draw(row):
            CardDrop.objects.create(
                at=now(), card_id=str(row.payload.get("card_id", "")), topic=row.topic
            )
            return
        self.inner.send(row)

    def lookup(self, row: Outbox) -> Seen:
        return self.inner.lookup(row)

    def failed(self, row: Outbox, error: str) -> None:
        self.inner.failed(row, error)


def install() -> None:
    """앱 ready 에서 — kit `kit_slack` 이 등록한 처리기를 감싼 것으로 바꾼다."""
    for topic in TOPICS:
        inner = outbox.handler_for(topic)
        if inner is None or isinstance(inner, Expiring):
            continue
        outbox.HANDLERS.register(topic, Expiring(inner), replace=True)


def dropped(since: datetime) -> int:
    """문맥 테넌트에서 `since` 뒤 버린 카드 알림 수."""
    return CardDrop.objects.filter(at__gte=since).count()
