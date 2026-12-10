"""운영자 화면 「Slack 알림 실패」 — 2시간 안에 못 올려 kit 가 버린 카드 알림 수(시나리오 13).

버리기는 kit 가 한다(`SLACK["CARD_EXPIRES_AFTER"]`): 줄은 `done`·`last_error=card_expired`
(dead 아님), 카드 줄 `SlackCard.expired_at` 이 정본이다. 여기서는 그 칸만 센다.
"""

from __future__ import annotations

from datetime import datetime

from sandcorp_kit.slack.models import SlackCard


def dropped(since: datetime) -> int:
    """문맥 테넌트에서 `since` 뒤 만료로 버린 카드 알림 수."""
    return SlackCard.objects.filter(expired_at__gte=since).count()
