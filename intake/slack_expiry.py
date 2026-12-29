"""운영자 화면 「Slack 알림 실패」 — 2시간 안에 못 올려 kit 가 버린 카드 알림과 채널 오류로 바로
dead 가 된 게시 수(시나리오 13),
「Slack 카드 다시 그리기 실패」 — 재시도 뒤에도 못 고친(dead) 카드 다시 그리기 수(#184).

버리기는 kit 가 한다(`SLACK["CARD_EXPIRES_AFTER"]`): 줄은 `done`·`last_error=card_expired`
(dead 아님), 카드 줄 `SlackCard.expired_at` 이 정본이다. 여기서는 그 칸만 센다.
"""

from __future__ import annotations

from datetime import datetime

from sandcorp_kit.core.context import current_tenant
from sandcorp_kit.core.models import Outbox
from sandcorp_kit.slack.interaction import TOPIC_DRAW
from sandcorp_kit.slack.models import SlackCard
from sandcorp_kit.slack.posting import TOPIC_POST


def dropped(since: datetime) -> int:
    """문맥 테넌트에서 `since` 뒤 못 올린 카드 알림 수 — 만료로 버린 것과, 채널이 없거나 앱이 쫓겨나
    바로 dead 로 끝난 것."""
    gone = Outbox.objects.filter(
        tenant=current_tenant(),
        topic=TOPIC_POST,
        status=Outbox.Status.DEAD,
        finished_at__gte=since,
    ).count()
    return SlackCard.objects.filter(expired_at__gte=since).count() + gone


def unfixed(since: datetime) -> int:
    """문맥 테넌트에서 `since` 뒤 dead 로 끝난 카드 다시 그리기 수
    (토큰 끊김·채널 없음·메시지 지워짐)."""
    return Outbox.objects.filter(
        tenant=current_tenant(),
        topic=TOPIC_DRAW,
        status=Outbox.Status.DEAD,
        finished_at__gte=since,
    ).count()
