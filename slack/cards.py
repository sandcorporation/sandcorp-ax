"""AX 카드를 kit `kit_slack` 카드 줄·전송에 잇는다(시나리오 4·9·10).

- 카드 종류 둘: 건 카드 `ax.case`(확인 필요·보류·확인됨·버림), 엑셀 쓰기 카드 `ax.write`.
  `render` 는 늘 **지금** 건 상태로 그린다 — kit 가 게시·다시 그리기 때 부른다. 그래서 게시 전에
  온 갱신도, 엇갈린 두 갱신도 마지막 카드가 현재 상태다.
- `post_case`(갈고리 `on_case_ready`): AI 후보 채움이 끝난 확인 필요 건을 업무 채널에 넣는다.
- `refresh`(갈고리 `on_card_change`): 건이 바뀌면 그 건의 카드를 다시 그리고, 엑셀 쓰기가 처음
  실패·불일치하면 쓰기 카드를 넣는다.
- `post_backlog`(Slack 다시 연결 뒤): 끊긴 동안 카드 없이 남은 확인 대기 건 카드를 최근 20장까지,
  넘치면 「외 M건은 웹에서」 카드 하나.
- `scrub`(갈고리 `on_case_purged`): 보관 기한이 지나 비운 건의 올린 카드를 「보관 기간이 지나 내용을
  지웠습니다」로 고친다(`render_case` 가 기한 지난 메일 건은 그 꼴로 그린다). 연결이 끊겨도 다시
  그리기 줄을 쌓는다 — kit 가 재시도하고 끝내 못 고치면 dead(운영자 화면
  「Slack 카드 다시 그리기 실패」).
  카드가 없거나 이미 그 꼴인 카드는 부르지 않는다.
- `post_limit`(갈고리 `on_ai_limit`): AI 월 사용 80%·100% 를 관리자 채널에 달마다 각 한 번.
  카드 대상 id 는 `<달>:<퍼센트>` — 카드 줄에 유일 제약이 없어 채널 줄을 잠그고 다시 본 뒤 넣는다.
- `handle_case`(kit 단추 처리기): [확인]은 공용 `confirm_draft(via=slack)`, [보류]는 웹 보류와
  같다. 사람 잇기·카드 줄 찾기(채널·ts)·테넌트는 kit 가 한 뒤 부른다. 권한은 이어진 멤버십의
  스코프로 본다. 거부 글·본인 답(`CardResult.reply`)은 kit 가 누른 사람에게만 보인다. 웹으로 가는
  단추는 `UNCHANGED` — 카드를 다시 그리지 않는다. [같음]·[장부에 쓰기]는 `slack.customer`.

모두 부르는 쪽 트랜잭션에서 kit 의 카드 줄·Outbox 줄만 쌓는다. 연결이 없거나 업무 채널이 비면
아무 일 없다.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import replace
from urllib.parse import urlsplit

from django.db import transaction
from django.db.models import QuerySet
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import current_tenant
from sandcorp_kit.core.errors import NotFound, NotPermitted, Rejected
from sandcorp_kit.core.models import Outbox, Tenant
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.core.scopes import has_scope
from sandcorp_kit.slack import conf, interaction, posting, service
from sandcorp_kit.slack.cards import (
    UNCHANGED,
    CardAction,
    CardResult,
    CardView,
    register_card_kind,
)
from sandcorp_kit.slack.models import SlackCard, SlackInstallation

from accounts import tenants
from accounts.money import monthly_limit, usd
from connector.models import Write
from intake import confirming, report, retention, services, shell, slack_card, slack_cases
from intake.card_hooks import Percent
from intake.models import Message
from slack import customer
from slack.models import AlreadyShown, SlackChannels

CASE = "ax.case"
WRITE = "ax.write"
WRITE_PREFIX = "axw"
LIMIT = "ax.limit"
LIMIT_PREFIX = "axl"
BACKLOG = "ax.backlog"
BACKLOG_PREFIX = "axb"
BACKLOG_MAX = 20  # 다시 연결 뒤 한 번에 보내는 밀린 건 카드 수
LINKS = frozenset(slack_card.LINK_BUTTONS)  # 웹으로 가는 단추 — Slack 이 알리기만 한다
# 카드를 넣는 주체 — 테넌트 확인에만 쓰인다(kit `post_card`).
SYSTEM = Principal(iss="kit:system", sub="ax.slack", kind="system", via="job", display="ax.slack")
LIVE = (Outbox.Status.PENDING, Outbox.Status.SENDING)
SCOPE = "intake.confirm"  # 웹 확인·보류 화면과 같은 스코프
NO_PERMISSION = "권한이 없습니다"
FAILED = "처리하지 못했습니다."
SUSPENDED = "정지된 회사라 처리하지 않았습니다."
# kit 가 처리기 뒤에 그 카드를 다시 그린다 — 처리 중인 건은 `refresh` 가 또 그리지 않는다.
_pressing: ContextVar[str] = ContextVar("ax_slack_pressing", default="")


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


def _already(case: slack_card.Case, message: Message) -> bool:
    mark = AlreadyShown.objects.filter(message_id=message.pk).first()
    return mark is not None and (mark.state, mark.at) == (case.state, case.at)


def render_case(tenant: Tenant, target_id: str) -> CardView:
    message = _message(target_id)
    if retention.expired(message.paste):
        return _purged_view(message)
    case = replace(slack_cases.case_of(message), proposal=customer.part(message))
    shape = slack_card.already_card(case) if _already(case, message) else slack_card.case_card(case)
    url = site_origin() + shell.case_url(message)
    return _view(message.state, shape, case_id=message.pk, url=url, prefix=slack_card.CASE_PREFIX)


def _purged_view(message: Message) -> CardView:
    shape = slack_card.purged_card()
    return _view("purged", shape, case_id=message.pk, url="", prefix=slack_card.CASE_PREFIX)


def render_write(tenant: Tenant, target_id: str) -> CardView:
    message = _message(target_id)
    shape = slack_cases.write_shape(message)
    if shape is None:
        raise NotFound("엑셀 쓰기 문제가 없던 건이다")
    url = f"{site_origin()}/t/{tenant.slug}/writes/"
    return _view("write", shape, case_id=message.pk, url=url, prefix=WRITE_PREFIX)


def render_limit(tenant: Tenant, target_id: str) -> CardView:
    month, _, percent = target_id.partition(":")
    cost = usd(report.ai_cost(report.month_of(month)))
    shape = slack_card.limit_card(
        100 if percent == "100" else 80, month, cost=cost, limit=usd(monthly_limit())
    )
    url = f"{site_origin()}/t/{tenant.slug}/members/"
    return _view("limit", shape, case_id="", url=url, prefix=LIMIT_PREFIX)


def _mark_already(message: Message) -> str:
    """이미 결정된 건 — 그 결정이 그대로인 동안 카드를 「이미 <상태>(이름)」으로."""
    case = slack_cases.case_of(message)
    AlreadyShown.objects.update_or_create(
        message_id=message.pk, defaults={"state": case.state, "at": case.at}
    )
    return "already"


@contextmanager
def _handling(message: Message) -> Iterator[None]:
    token = _pressing.set(message.pk)
    try:
        yield
    finally:
        _pressing.reset(token)


def handle_case(action: CardAction) -> str | CardResult:
    """건 카드 단추 한 번. DB 만 쓴다(카드 다시 그리기·본인 답은 kit 가 같은 트랜잭션에 쌓는다)."""
    if action.action in LINKS:
        return UNCHANGED  # 웹으로 가는 단추 — 할 일 없음
    if tenants.suspended(action.tenant):
        raise Rejected(SUSPENDED)
    if action.action in customer.BUTTONS:
        message = _message(action.target_id)
        with _handling(message):
            return customer.press(action, message)
    button: slack_card.Button
    if action.action == "confirm":
        button = "confirm"
    elif action.action == "hold":
        button = "hold"
    else:
        raise Rejected(FAILED)
    if not has_scope(action.principal.scopes, SCOPE):
        raise NotPermitted(NO_PERMISSION)
    message = _message(action.target_id)
    user = action.membership.user
    step = slack_card.press(
        slack_cases.case_of(message), button, by=slack_cases.person(user), at=now()
    )
    if step.effect == "already":
        return _mark_already(message)
    if step.effect == "fill":
        return CardResult(step.effect, step.reply)  # 빈 칸 — 카드는 빈 칸 꼴로 다시 그린다
    try:
        with _handling(message):
            if step.effect == "hold":
                services.hold(message.pk, user)
            elif confirming.confirm_draft(message.pk, user, via="slack"):
                return CardResult("fill", slack_card.FILL_ON_WEB)  # 누를 때 빈 칸이 생겼다
    except services.AlreadyDecided:  # 읽은 뒤 누가 먼저 결정했다
        message.refresh_from_db()
        return _mark_already(message)
    return step.effect


def handle_write(action: CardAction) -> CardResult:
    return UNCHANGED  # 쓰기 카드엔 웹으로 가는 단추뿐이다


def render_backlog(tenant: Tenant, target_id: str) -> CardView:
    more = int(target_id.partition(":")[0])
    url = f"{site_origin()}/t/{tenant.slug}/"
    return _view(
        "backlog", slack_card.backlog_card(more), case_id="", url=url, prefix=BACKLOG_PREFIX
    )


def handle_limit(action: CardAction) -> CardResult:
    return UNCHANGED  # 한도·밀린 건 카드엔 웹으로 가는 단추뿐이다


def register() -> None:
    register_card_kind(CASE, prefix=slack_card.CASE_PREFIX, handle=handle_case, render=render_case)
    register_card_kind(WRITE, prefix=WRITE_PREFIX, handle=handle_write, render=render_write)
    register_card_kind(LIMIT, prefix=LIMIT_PREFIX, handle=handle_limit, render=render_limit)
    register_card_kind(BACKLOG, prefix=BACKLOG_PREFIX, handle=handle_limit, render=render_backlog)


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


def _waiting() -> QuerySet[Message]:
    """`STALE_AFTER` 안에 붙여넣은 확인 대기 건 중 카드가 없는 것 — 새로 가장 최근 순."""
    carded = SlackCard.objects.filter(target_kind=CASE).values("target_id")
    return (
        Message.objects.filter(
            state=Message.State.PENDING, paste__pasted_at__gte=now() - conf.stale_after()
        )
        .exclude(pk__in=carded)
        .exclude(reading__in=Message.BUSY)  # 읽기가 끝나면 그때 넣는다
        .order_by("-paste__pasted_at", "-position")
    )


def unsent() -> int:
    """카드가 안 간 확인 대기 건 수 — 다시 연결하면 `post_backlog` 가 보낼 건과 같다."""
    return _waiting().count() if _channel() else 0


def post_backlog() -> int:
    """다시 연결된 뒤 — 끊긴 동안 카드 없이 남은 확인 대기 건의 카드를 넣는다. 넣은 건 수.

    `STALE_AFTER` 안에 붙여넣은 확인 대기 건 중 카드가 없는 것만, 최근 `BACKLOG_MAX` 건(오래된
    것부터 게시)과 넘친 수를 알리는 카드 하나. 처리됐거나 닫힌 건·카드가 있는 건은 넣지 않는다.
    """
    installation, channel = _installation(), _channel()
    if installation is None or not channel:
        return 0
    waiting = _waiting()
    recent = list(waiting[:BACKLOG_MAX])
    more = waiting.count() - len(recent)
    with transaction.atomic():
        if more > 0:
            posting.post_card(SYSTEM, BACKLOG, f"{more}:{now().isoformat()}", channel)
        for message in reversed(recent):
            posting.post_card(SYSTEM, CASE, message.pk, channel)
    return len(recent)


def _redraw(
    installation: SlackInstallation, kind: str, message: Message, render: Callable[..., CardView]
) -> None:
    """그 건의 그 종류 카드 가운데 지금 모습과 다르게 그려진 것이 있으면 다시 그린다."""
    cards = [c for c in _cards(installation, kind, message) if _alive(c)]
    if not cards or (len(cards) == 1 and _pressing.get() == message.pk):
        return  # 눌린 카드는 kit 가 처리기 뒤에 다시 그린다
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
    problem = Write.objects.filter(
        message=message, target=slack_cases.EXCEL, status__in=slack_cases.PROBLEMS
    ).exists()
    if problem and (channel := _channel()):
        posting.post_card(SYSTEM, WRITE, message.pk, channel)


def scrub(message: Message) -> None:
    """보관 기한이 지나 비운 건 — 올린 건 카드를 지운 꼴로 다시 그린다(아직 올리는 중인 카드는
    게시 때 그 꼴로 그려진다). 설치가 끊겼어도 줄을 쌓아 kit 가 실패로 남기게 한다."""
    state = _purged_view(message).state
    cards = SlackCard.objects.filter(
        target_kind=CASE, target_id=message.pk, ts__isnull=False, expired_at__isnull=True
    ).exclude(last_state=state)
    for card in cards:
        interaction.redraw(card)


def post_limit(percent: Percent, month: str) -> None:
    """AI 월 사용 알림을 관리자 채널에 — 그달 그 퍼센트 카드가 이미 있으면 그대로."""
    installation, channel = _installation(), SlackChannels.current().admin_channel_id
    if installation is None or not channel:
        return  # 관리자 채널이 비면 메일만
    target = f"{month}:{percent}"
    if SlackCard.objects.filter(target_kind=LIMIT, target_id=target).exists():
        return
    # 키트 카드 줄에는 (테넌트·종류·대상) 유일 제약이 없다 — 채널 줄을 잠가 한 번에 한 쪽만 넣는다.
    with transaction.atomic():
        locked = SlackChannels.objects.select_for_update().filter(pk=SlackChannels.current().pk)
        if not locked.exists():
            return
        if SlackCard.objects.filter(target_kind=LIMIT, target_id=target).exists():
            return  # 먼저 넣은 쪽이 있다
        posting.post_card(SYSTEM, LIMIT, target, channel)
