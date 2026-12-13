"""90일 지우기 뒤 그 건의 Slack 카드(#184): 「보관 기간이 지나 내용을 지웠습니다」로 고쳐 고객 주소·
본문 조각·단추를 뺀다. Slack 고치기가 실패해도 지우기는 남고, 끝내 못 고치면 운영자 화면에 남는다.
카드가 없는 건·이미 고친 카드는 다시 부르지 않는다."""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.contrib.auth import get_user_model
from django.test import Client
from sandcorp_kit.core import worker
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Outbox
from sandcorp_kit.slack import fake, interaction, service
from sandcorp_kit.slack.models import SlackCard, SlackInstallation

from accounts.testing import Seat
from intake import card_hooks, flows, retention, services
from intake.models import FlowDef, Message, Paste
from intake.slack_card import PURGED
from slack.models import SlackChannels
from slack.tests import test_cards
from slack.tests.test_cards import T0, TOKEN, _buttons, _card, _lines, _paste, _posted

pytestmark = pytest.mark.usefixtures("recorded_drafts")

a = test_cards.a
_fake = test_cards._fake
ADDRESS = "kim@example.com"
LATER = T0 + timedelta(days=91)


def _mail_case(who: Seat) -> Message:
    with with_tenant(who.tenant), use_clock(FixedClock(T0)):
        FlowDef.objects.get_or_create(
            key="inquiry",
            defaults={
                "name": "문의 응대",
                "source": "mail",
                "target": "mail_reply",
                "fields": [{"id": "f1", "name": "답장 초안", "type": "long"}],
            },
        )
        paste = services.receive_paste(
            f"배송 문의\n\n{ADDRESS} 입니다. 언제 와요?",
            None,
            flows.find("inquiry"),
            source=Paste.Source.MAIL,
            extra={"sender": ADDRESS, "subject": "배송 문의"},
        )
        m = paste.messages.get()
        card_hooks.cases_ready([m])
    return m


def _work(at: timedelta = timedelta()) -> None:
    with use_clock(FixedClock(LATER + at)):
        worker.run_once("test")


def _purge(who: Seat) -> retention.Purged:
    with with_tenant(who.tenant), use_clock(FixedClock(LATER)):
        return retention.purge()


def _draws(who: Seat) -> list[Outbox]:
    with with_tenant(who.tenant):
        return list(Outbox.objects.filter(topic=interaction.TOPIC_DRAW))


def _unfixed_row(who: Seat) -> str:
    user = get_user_model().objects.create(
        username="ops@example.test", email="ops@example.test", is_staff=True
    )
    ops = Client()
    ops.force_login(user)
    page = ops.get(f"/ops/tenants/{who.tenant.slug}/flow/").content.decode()
    start = page.index("Slack 카드 다시 그리기 실패")
    return page[start : page.index("</dd>", start)]


def test_purge_rewrites_posted_mail_card_without_address_or_buttons(a: Seat) -> None:
    m = _mail_case(a)
    _paste(a)  # 붙여넣기 건(메일 아님)의 카드는 그대로
    with with_tenant(a.tenant):
        order = Message.objects.exclude(pk=m.pk).first()
    assert order is not None
    with use_clock(FixedClock(T0 + timedelta(minutes=1))):
        worker.run_once("test")
    assert ADDRESS in "\n".join(_lines(_card(a, m)))
    assert _buttons(_card(a, m))
    before = _card(a, order).blocks

    assert _purge(a).pastes == 1
    _work()
    card = _card(a, m)
    assert _lines(card) == [PURGED]
    assert _buttons(card) == []
    assert ADDRESS not in card.text + str(card.blocks)
    assert _card(a, order).blocks == before
    (draw,) = _draws(a)
    assert draw.status == Outbox.Status.DONE

    _purge(a)  # 이미 고친 카드 — 다시 부르지 않는다
    with with_tenant(a.tenant):
        m.refresh_from_db()
        card_hooks.case_purged(m)
    assert len(_draws(a)) == 1


def test_case_without_card_is_not_called(a: Seat) -> None:
    with with_tenant(a.tenant):
        SlackChannels.objects.update(work_channel_id="")  # 업무 채널이 비어 카드를 올리지 않았다
    _mail_case(a)
    with with_tenant(a.tenant):
        assert not SlackCard.objects.exists()
    assert _purge(a).pastes == 1
    assert _draws(a) == []
    assert _posted() == []


@pytest.mark.parametrize("broken", ["deleted", "disconnected"])
def test_slack_failure_keeps_purge_and_shows_on_ops_screen(a: Seat, broken: str) -> None:
    m = _mail_case(a)
    with use_clock(FixedClock(T0 + timedelta(minutes=1))):
        worker.run_once("test")
    if broken == "deleted":
        fake.WORKSPACES[TOKEN].messages.clear()  # 채널에서 메시지가 지워졌다
    else:
        with with_tenant(a.tenant):
            service.mark_invalid(SlackInstallation.objects.get(), service.REASON_INVALID_AUTH)

    assert _purge(a).pastes == 1
    _work()
    (draw,) = _draws(a)
    assert draw.status == Outbox.Status.DEAD
    with with_tenant(a.tenant):
        m.refresh_from_db()
        assert m.text == "" and m.paste.text == ""
    with use_clock(FixedClock(LATER + timedelta(minutes=1))):
        assert _unfixed_row(a).endswith("<dd>1(최근 24시간)")


def test_card_hook_error_does_not_undo_purge(a: Seat, monkeypatch: pytest.MonkeyPatch) -> None:
    m = _mail_case(a)

    def broken(message: Message) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr(card_hooks, "PURGE_HOOKS", [broken])
    assert _purge(a).pastes == 1
    with with_tenant(a.tenant):
        m.refresh_from_db()
        assert m.text == "" and m.paste.text == ""
