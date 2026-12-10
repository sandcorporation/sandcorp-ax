"""AX 카드를 kit `kit_slack` 카드 줄·전송에 잇는다(시나리오 4·9·10).

- 카드 종류 둘: 건 카드 `ax.case`(확인 필요·보류·확인됨·버림), 엑셀 쓰기 카드 `ax.write`.
  `render` 는 늘 **지금** 건 상태로 그린다 — kit 가 게시·다시 그리기 때 부른다. 그래서 게시 전에
  온 갱신도, 엇갈린 두 갱신도 마지막 카드가 현재 상태다.
- `post_case`(갈고리 `on_case_ready`): AI 후보 채움이 끝난 확인 필요 건을 업무 채널에 넣는다.
- `refresh`(갈고리 `on_card_change`): 건이 바뀌면 그 건의 카드를 다시 그리고, 엑셀 쓰기가 처음
  실패·불일치하면 쓰기 카드를 넣는다.

모두 부르는 쪽 트랜잭션에서 kit 의 카드 줄·Outbox 줄만 쌓는다. 연결이 없거나 업무 채널이 비면
아무 일 없다.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from urllib.parse import urlsplit

from sandcorp_kit.core.context import current_tenant
from sandcorp_kit.core.errors import NotFound, Rejected
from sandcorp_kit.core.models import Outbox, Tenant
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.slack import conf, posting, service
from sandcorp_kit.slack.cards import CardAction, CardView, register_card_kind
from sandcorp_kit.slack.models import SlackCard, SlackInstallation

from connector.models import Write
from intake import slack_card, slack_cases
from intake.models import Message
from slack.models import SlackChannels

CASE = "ax.case"
WRITE = "ax.write"
WRITE_PREFIX = "axw"
LINKS = frozenset(slack_card.LINK_BUTTONS)  # 웹으로 가는 단추 — Slack 이 알리기만 한다
# 카드를 넣는 주체 — 테넌트 확인에만 쓰인다(kit `post_card`).
SYSTEM = Principal(iss="kit:system", sub="ax.slack", kind="system", via="job", display="ax.slack")
LIVE = (Outbox.Status.PENDING, Outbox.Status.SENDING)


def site_origin() -> str:
    """우리 사이트 뿌리 — Slack 앱에 등록한 콜백 주소(`SLACK.REDIRECT_URI`)의 스킴·호스트."""
    parts = urlsplit(conf.redirect_uri())
    return f"{parts.scheme}://{parts.netloc}"


def _state(prefix: str, shape: slack_card.Shape) -> str:
    """`SlackCard.last_state`(64자) — 그린 모습이 같으면 같은 글. 같으면 다시 그리지 않는다."""
    digest = hashlib.sha256("\n".join((*shape.lines, *shape.buttons)).encode()).hexdigest()
    return f"{prefix}:{digest[:24]}"


def _view(state: str, shape: slack_card.Shape, *, case_id: str, url: str, prefix: str) -> CardView:
    blocks = slack_card.blocks(shape, case_id=case_id, web_url=url, prefix=prefix)
    return CardView(_state(state, shape), shape.status or shape.lines[0], blocks)


def _message(target_id: str) -> Message:
    message = Message.objects.select_related("paste", "decided_by").filter(pk=target_id).first()
    if message is None:
        raise NotFound("건이 없다")
    return message


def render_case(tenant: Tenant, target_id: str) -> CardView:
    message = _message(target_id)
    shape = slack_card.case_card(slack_cases.case_of(message))
    url = f"{site_origin()}/t/{tenant.slug}/?m={message.pk}"
    return _view(message.state, shape, case_id=message.pk, url=url, prefix=slack_card.CASE_PREFIX)


def render_write(tenant: Tenant, target_id: str) -> CardView:
    message = _message(target_id)
    shape = slack_cases.write_shape(message)
    if shape is None:
        raise NotFound("엑셀 쓰기 문제가 없던 건이다")
    url = f"{site_origin()}/t/{tenant.slug}/writes/"
    return _view("write", shape, case_id=message.pk, url=url, prefix=WRITE_PREFIX)


def handle_case(action: CardAction) -> str:
    if action.action in LINKS:
        return action.action
    raise Rejected("처리하지 못했습니다.")  # 확인·보류 단추는 #81


def handle_write(action: CardAction) -> str:
    return action.action  # 쓰기 카드엔 웹으로 가는 단추뿐이다


def register() -> None:
    register_card_kind(CASE, prefix=slack_card.CASE_PREFIX, handle=handle_case, render=render_case)
    register_card_kind(WRITE, prefix=WRITE_PREFIX, handle=handle_write, render=render_write)


# ── 넣기·다시 그리기 ─────────────────────────────────────────────────────────────────────


def _installation() -> SlackInstallation | None:
    try:
        return service.connected_installation()
    except NotFound:
        return None


def _channel() -> str:
    return SlackChannels.current().work_channel_id


def _alive(card: SlackCard) -> bool:
    """올랐거나 아직 올리는 중인 카드 — 게시를 버렸거나 포기한 카드는 다시 그리지 않는다."""
    if card.ts is not None:
        return True
    return Outbox.objects.filter(
        topic=posting.TOPIC_POST, idempotency_key=posting.post_key(card.pk), status__in=LIVE
    ).exists()


def _cards(installation: SlackInstallation, kind: str, message: Message) -> list[SlackCard]:
    return list(
        SlackCard.objects.filter(installation=installation, target_kind=kind, target_id=message.pk)
    )


def post_case(message: Message) -> None:
    """확인 필요 건 카드를 넣는다(이미 있으면 그대로). 게시 때 그때의 상태로 그린다."""
    installation, channel = _installation(), _channel()
    if installation is None or not channel or message.state not in Message.OPEN:
        return
    if _cards(installation, CASE, message):
        return
    posting.post_card(SYSTEM, CASE, message.pk, channel)


def _redraw(
    installation: SlackInstallation, kind: str, message: Message, render: Callable[..., CardView]
) -> None:
    """그 건의 그 종류 카드 가운데 지금 모습과 다르게 그려진 것이 있으면 다시 그린다."""
    cards = [c for c in _cards(installation, kind, message) if _alive(c)]
    if not cards:
        return
    state = render(current_tenant(), message.pk).state
    if any(c.last_state != state for c in cards):
        posting.redraw(kind, message.pk)


def refresh(message: Message) -> None:
    """건이 바뀌었다 — 그 건 카드를 지금 상태로, 엑셀 쓰기 문제가 처음이면 쓰기 카드를 넣는다."""
    installation = _installation()
    if installation is None:
        return
    _redraw(installation, CASE, message, render_case)
    if _cards(installation, WRITE, message):
        _redraw(installation, WRITE, message, render_write)
        return
    problem = Write.objects.filter(message=message, status__in=slack_cases.PROBLEMS).exists()
    if problem and (channel := _channel()):
        posting.post_card(SYSTEM, WRITE, message.pk, channel)
