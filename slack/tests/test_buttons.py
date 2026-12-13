"""카드 [확인]·[보류] 단추와 사람 잇기 — kit 가짜 Slack 에 서명한 단추 콜백으로(시나리오 5–8, #81).

콜백은 kit 가 서명·시각을 보고 Outbox 줄만 쌓는다. 일꾼이 돌면 kit 가 사람을 잇고 카드 줄을 찾아
ax 처리기(`slack.cards.handle_case`)를 부르고, 카드를 지금 상태로 다시 그린다.
"""

from __future__ import annotations

import itertools
import json
from typing import Any
from urllib.parse import urlencode

import pytest
from django.contrib.auth.models import User
from django.test import Client
from sandcorp_kit.core.clock import now, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Membership, Outbox
from sandcorp_kit.perm.models import RoleAssignment
from sandcorp_kit.slack import fake, receive, replies, service, signing
from sandcorp_kit.slack.models import SlackCard

from accounts.models import Invite
from accounts.testing import Seat, seat
from connector.models import Write
from intake.models import Handoff, LedgerEntry, Message
from orders import reference
from slack.cards import CASE
from slack.models import SlackChannels
from slack.tests.test_cards import (
    BATCH,
    DATA,
    TOKEN,
    WORK,
    _at,
    _buttons,
    _card,
    _lines,
    _paste,
    _work,
)

SECRET = "test-only-slack-signing-secret"
# kit 는 Slack 의 응답 주소(hooks.slack.com)만 싣는다 — 가짜 어댑터라 바깥으로 나가지 않는다.
RESPONSE_URL = "https://hooks.slack.com/actions/T0ALPHA/1/x"
TEAM = "T0ALPHA"
STAFF = "U0STAFF"
_triggers = itertools.count(1)

pytestmark = pytest.mark.usefixtures("_fake", "recorded_drafts")


@pytest.fixture
def _fake() -> Any:
    fake.reset()
    yield
    fake.reset()


@pytest.fixture
def a(db: None) -> Seat:
    s = seat("alpha")
    space = fake.workspace(TOKEN, TEAM, channels=(WORK,))
    with with_tenant(s.tenant):
        reference.replace(json.loads(DATA.read_text()))
        service.store_installation(s.tenant, team_id=TEAM, bot_token=TOKEN)
        SlackChannels.objects.create(work_channel_id=WORK, work_channel_name="주문-접수")
    staff = seat("alpha", role=Invite.Role.STAFF)
    staff.user.first_name = "김직원"
    staff.user.save()
    fake.add_user(space, STAFF, email=staff.user.email.upper())  # 메일은 대소문자 무시
    return s


def _cards_up(who: Seat) -> list[Message]:
    messages = _paste(who, BATCH)
    _work()
    return messages


def _press(
    who: Seat,
    m: Message,
    button: str,
    *,
    user: str = STAFF,
    team: str = TEAM,
    user_team: str | None = None,
    channel: str | None = None,
    ts: str | None = None,
    trigger: str | None = None,
    at: float = 3,
    response_url: str = "https://hooks.slack.example.test/actions/1",  # kit 가 싣지 않는 주소
) -> int:
    """누른 사람의 Slack 사용자 `user` 가 `m` 카드의 `button` 을 누른다. 일꾼까지 돌린다."""
    with with_tenant(who.tenant):
        card = SlackCard.objects.get(target_kind=CASE, target_id=m.pk)
    payload = {
        "type": "block_actions",
        "team": {"id": team},
        "user": {"id": user, "team_id": user_team or team},
        "channel": {"id": channel or card.channel},
        "message": {"ts": ts or card.ts},
        "trigger_id": trigger or f"tr-{next(_triggers)}",
        "response_url": response_url,
        "actions": [{"action_id": f"ax:{button}", "value": m.pk}],
    }
    body = urlencode({"payload": json.dumps(payload)}).encode()
    with use_clock(_at(at)):
        stamp = str(int(now().timestamp()))
        status = (
            Client()
            .post(
                "/kit/slack/interactivity/",
                body,
                content_type="application/x-www-form-urlencoded",
                headers={
                    "X-Slack-Request-Timestamp": stamp,
                    "X-Slack-Signature": signing.sign(SECRET, stamp, body),
                },
            )
            .status_code
        )
    _work(at)
    _work(at)  # 처리기가 쌓은 다시 그리기
    return status


def _said(user: str = STAFF) -> list[str]:
    return [e.text for e in fake.WORKSPACES[TOKEN].ephemerals if e.user == user]


def _state(who: Seat, m: Message) -> str:
    with with_tenant(who.tenant):
        return str(Message.objects.get(pk=m.pk).state)


def _updates(who: Seat, m: Message) -> int:
    return _card(who, m).updates


def _unchanged(who: Seat, m: Message, *, updates: int = 0) -> None:
    with with_tenant(who.tenant):
        assert Message.objects.get(pk=m.pk).state == Message.State.PENDING
        assert not LedgerEntry.objects.filter(
            message_id=m.pk,
            action__in=(LedgerEntry.Action.CONFIRMED, LedgerEntry.Action.HELD),
        ).exists()
        assert not Write.objects.filter(message_id=m.pk).exists()
    assert _updates(who, m) == updates


# ── 시나리오 5: [확인] ─────────────────────────────────────────────────────────────────


def test_confirm_button_confirms_like_web(a: Seat) -> None:
    first, second = _cards_up(a)
    with with_tenant(a.tenant):
        assert _press(a, first, "confirm") == 200
        m = Message.objects.get(pk=first.pk)
        assert m.state == Message.State.CONFIRMED
        assert m.decided_by is not None and m.decided_by.first_name == "김직원"
        entry = LedgerEntry.objects.get(message=m, action=LedgerEntry.Action.CONFIRMED)
        assert entry.data["via"] == "slack"
        assert Write.objects.filter(message=m).exists()  # 웹 확인처럼 엑셀 쓰기 일감
        assert Message.objects.get(pk=second.pk).state == Message.State.PENDING
    card = _card(a, first)
    assert _lines(card)[-2] == "확인됨 · 김직원 · 04-14 09:03"
    assert _buttons(card) == []
    assert card.updates == 1  # 한 번 누름에 다시 그리기 한 번
    assert _said() == []


def test_not_an_order_confirm_card_says_what_it_closed_as(a: Seat) -> None:
    first = _paste(a, BATCH)[0]
    with with_tenant(a.tenant):
        Message.objects.filter(pk=first.pk).update(draft={**first.draft, "kind": "other"})
    _work()
    assert _buttons(_card(a, first))[0] == "주문 아님"
    assert _press(a, first, "confirm") == 200
    assert _state(a, first) == Message.State.CONFIRMED
    lines = _lines(_card(a, first))
    assert lines[1:3] == ["주문", "주문 아님"]
    assert lines[-2] == "확인됨(주문 아님) · 김직원 · 04-14 09:03"


def test_confirm_button_works_hours_after_posting(a: Seat) -> None:
    first, _ = _cards_up(a)
    assert _press(a, first, "confirm", at=180) == 200  # 게시 3시간 뒤
    assert _state(a, first) == Message.State.CONFIRMED
    card = _card(a, first)
    assert _lines(card)[-2] == "확인됨 · 김직원 · 04-14 12:00"
    assert _said() == []


def test_confirm_with_blank_tells_fill_on_web(a: Seat) -> None:
    first, _ = _cards_up(a)
    with with_tenant(a.tenant):  # 카드를 그린 뒤에 빈 칸이 생겼다
        m = Message.objects.get(pk=first.pk)
        Message.objects.filter(pk=m.pk).update(draft={**m.draft, "customer": {"code": None}})
    _press(a, first, "confirm")
    assert _said() == ["웹에서 채우세요"]
    _unchanged(a, first, updates=1)  # 건은 그대로, 카드는 빈 칸 꼴로 다시 그린다


def test_confirm_with_blank_redraws_blank_shape(a: Seat) -> None:
    first, _ = _cards_up(a)
    with with_tenant(a.tenant):
        m = Message.objects.get(pk=first.pk)
        Message.objects.filter(pk=m.pk).update(draft={**m.draft, "customer": {"code": None}})
    _press(a, first, "confirm")
    assert _said() == ["웹에서 채우세요"]
    assert _buttons(_card(a, first)) == ["웹에서 채우기", "넘길 일로 보류", "웹에서 열기"]


# ── 시나리오 6: [보류] ─────────────────────────────────────────────────────────────────


def test_hold_button_holds_like_web(a: Seat) -> None:
    first, _ = _cards_up(a)
    _press(a, first, "hold")
    with with_tenant(a.tenant):
        m = Message.objects.get(pk=first.pk)
        assert m.state == Message.State.HELD
        assert LedgerEntry.objects.get(message=m, action=LedgerEntry.Action.HELD).actor_id
        assert Handoff.objects.filter(message=m, to=Handoff.HELD, done_at=None).exists()
    card = _card(a, first)
    assert _lines(card)[-2] == "보류 · 김직원 · 04-14 09:03"
    assert _buttons(card) == ["확인", "웹에서 열기"]
    assert card.updates == 1
    _press(a, first, "confirm", at=4)  # 보류한 건을 Slack 에서 확인
    assert _state(a, first) == Message.State.CONFIRMED
    with with_tenant(a.tenant):
        assert Handoff.objects.get(message_id=first.pk, to=Handoff.HELD).done_at is not None


# ── 시나리오 7: 권한 없음·잇기 실패 ─────────────────────────────────────────────────────


def test_member_without_confirm_scope_is_refused(a: Seat) -> None:
    first, _ = _cards_up(a)
    with with_tenant(a.tenant):
        staff = User.objects.get(first_name="김직원")
        RoleAssignment.objects.filter(membership__user=staff).delete()
    _press(a, first, "confirm")
    _press(a, first, "hold")
    assert _said() == ["권한이 없습니다", "권한이 없습니다"]
    _unchanged(a, first)


def _other_user(a: Seat, user_id: str, **kwargs: Any) -> None:
    fake.add_user(fake.WORKSPACES[TOKEN], user_id, **kwargs)


def test_guest_is_refused(a: Seat) -> None:
    first, _ = _cards_up(a)
    email = "staff@alpha.example.test"
    _other_user(a, "U0GUEST", email=email, restricted=True)
    _other_user(a, "U0ULTRA", email=email, ultra_restricted=True)
    _press(a, first, "confirm", user="U0GUEST")
    _press(a, first, "confirm", user="U0ULTRA")
    assert _said("U0GUEST") == ["게스트 계정으로는 이 단추를 쓸 수 없습니다."]
    assert _said("U0ULTRA") == ["게스트 계정으로는 이 단추를 쓸 수 없습니다."]
    _unchanged(a, first)


def test_mail_matching_no_member_or_two_is_refused(a: Seat) -> None:
    first, _ = _cards_up(a)
    _other_user(a, "U0NOBODY", email="nobody@alpha.example.test")
    _other_user(a, "U0NOMAIL")
    # 같은 메일(대소문자만 다른)의 활성 멤버가 둘
    twin = User.objects.create(username="twin", email="Twin@alpha.example.test")
    seat("alpha", email="twin@alpha.example.test")
    with with_tenant(a.tenant):
        Membership.objects.create(tenant=a.tenant, user=twin, status=Membership.Status.ACTIVE)
    _other_user(a, "U0TWIN", email="twin@alpha.example.test")
    # 다른 워크스페이스 사람(공유 채널)
    _other_user(a, "U0OUTSIDE", email="staff@alpha.example.test")
    for user in ("U0NOBODY", "U0NOMAIL", "U0TWIN"):
        _press(a, first, "confirm", user=user)
        assert _said(user) == ["AX 계정과 같은 메일의 Slack 계정이 아닙니다"]
    _press(a, first, "confirm", user="U0OUTSIDE", user_team="T0OTHER")
    assert _said("U0OUTSIDE") == ["AX 계정과 같은 메일의 Slack 계정이 아닙니다"]
    _unchanged(a, first)


def test_other_tenant_card_and_wrong_channel_ts_are_refused(a: Seat) -> None:
    first, _ = _cards_up(a)
    b = seat("bravo")
    fake.workspace("xoxb-T0BRAVO", "T0BRAVO", channels=(WORK,)).seq = 100  # ts 가 겹치지 않게
    with with_tenant(b.tenant):
        reference.replace(json.loads(DATA.read_text()))
        service.store_installation(b.tenant, team_id="T0BRAVO", bot_token="xoxb-T0BRAVO")
        SlackChannels.objects.create(work_channel_id=WORK, work_channel_name="주문")
    (theirs, _) = _paste(b, BATCH)[:2]
    _work()
    with with_tenant(b.tenant):
        bravo_card = SlackCard.objects.get(target_kind=CASE, target_id=theirs.pk)
    # alpha 사람이 alpha team 으로, bravo 카드의 채널·ts 와 bravo 건 id 를 보낸다
    _press(a, first, "confirm", channel=bravo_card.channel, ts=str(bravo_card.ts))
    # 채널·ts 가 맞지 않는 카드
    _press(a, first, "confirm", channel="C0ELSE")
    _press(a, first, "hold", ts="1700000000.999999")
    _unchanged(a, first)
    with with_tenant(b.tenant):
        assert Message.objects.get(pk=theirs.pk).state == Message.State.PENDING
    assert fake.WORKSPACES["xoxb-T0BRAVO"].messages[(WORK, str(bravo_card.ts))].updates == 0


# ── 시나리오 8: 이미 결정됨·두 번 누름 ────────────────────────────────────────────────


def test_same_button_twice_applies_once(a: Seat) -> None:
    first, _ = _cards_up(a)
    _press(a, first, "confirm", trigger="tr-same")
    _press(a, first, "confirm", trigger="tr-same")  # Slack 재전송
    with with_tenant(a.tenant):
        assert Outbox.objects.filter(topic=receive.TOPIC_INTERACTION).count() == 1
    _press(a, first, "confirm", at=5)  # 다시 누름
    with with_tenant(a.tenant):
        assert (
            LedgerEntry.objects.filter(
                message_id=first.pk, action=LedgerEntry.Action.CONFIRMED
            ).count()
            == 1
        )
        assert Write.objects.filter(message_id=first.pk).count() == 1
    card = _card(a, first)
    assert _lines(card)[-2] == "이미 확인됨(김직원) · 04-14 09:03"
    assert _buttons(card) == []


def test_decided_on_web_then_button_says_already(a: Seat) -> None:
    first, second = _cards_up(a)
    with use_clock(_at(2)):
        a.client.post(a.url(f"m/{second.id}/"), {"action": "skip"})
    _work(2)
    _press(a, second, "hold")
    assert _state(a, second) == Message.State.SKIPPED
    assert _lines(_card(a, second))[-2] == "이미 버림(owner) · 04-14 09:02"
    _press(a, first, "hold")
    _press(a, first, "hold", at=4)  # 보류한 건에 또 [보류]
    with with_tenant(a.tenant):
        assert (
            LedgerEntry.objects.filter(message_id=first.pk, action=LedgerEntry.Action.HELD).count()
            == 1
        )
    card = _card(a, first)
    assert _lines(card)[-2] == "이미 보류(김직원) · 04-14 09:03"
    assert _buttons(card) == ["확인", "웹에서 열기"]
    # 이미 그린 「이미」 꼴은 다음 갱신에서 지금 상태로 돌아간다
    with use_clock(_at(6)):
        a.client.post(a.url(f"m/{second.id}/"), {"action": "restore"})
    _work(6)
    assert _lines(_card(a, second))[-2] == "확인 필요"


# ── 웹으로 가는 단추 ─────────────────────────────────────────────────────────────────


def test_link_buttons_change_nothing(a: Seat) -> None:
    first, _ = _cards_up(a)
    _press(a, first, "open")
    _press(a, first, "fill")
    assert _said() == []
    assert _state(a, first) == Message.State.PENDING


def test_link_buttons_do_not_redraw(a: Seat) -> None:
    first, _ = _cards_up(a)
    _press(a, first, "open")
    assert _updates(a, first) == 0


# ── 끊긴 설치 ────────────────────────────────────────────────────────────────────────


def test_button_after_disconnect_says_disconnected(
    a: Seat, django_capture_on_commit_callbacks: Any
) -> None:
    first, _ = _cards_up(a)
    with (
        with_tenant(a.tenant),
        use_clock(_at(2)),
        django_capture_on_commit_callbacks(execute=True),
    ):
        from sandcorp_kit.core.ops import system_principal

        service.disconnect(system_principal("cli:test", "cli"))
    assert ("auth.revoke", "", "") in fake.CALLS  # 끊기가 커밋된 뒤 토큰을 폐기한다
    _press(a, first, "confirm", response_url=RESPONSE_URL)
    assert [r.text for r in fake.RESPONSES] == [replies.text("DISCONNECTED")]
    assert _state(a, first) == Message.State.PENDING
