"""정지 중 들어온 메일(명세 S13, #295): 건으로만 받고, AI·Slack 카드는 되살린 뒤 한 번씩 돈다."""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import timedelta

import pytest
from sandcorp_kit.ai.llm import JSON, LlmResponse, Usage
from sandcorp_kit.ai.providers import FakeProvider
from sandcorp_kit.ai.slots import llm_provider
from sandcorp_kit.core import worker
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.slack import fake as slack_fake
from sandcorp_kit.slack import service

from accounts import tenants
from accounts.testing import Seat
from intake.models import FlowSettings
from intake.tests.test_mail_in import T0, _cases, _mail, _post, desk
from slack.models import SlackChannels
from slack.tests.test_cards import TOKEN, WORK

__all__ = ["desk"]


@pytest.fixture(autouse=True)
def _slack() -> Iterator[None]:
    slack_fake.reset()
    yield
    slack_fake.reset()


def _work(minutes: float) -> None:
    with use_clock(FixedClock(T0 + timedelta(minutes=minutes))):
        worker.run_once("test")
        worker.run_once("test")  # AI 가 끝난 뒤 쌓인 카드 게시


def _set(who: Seat, status: Tenant.Status, minutes: float) -> None:
    with use_clock(FixedClock(T0 + timedelta(minutes=minutes))):
        tenants.set_status(who.tenant, status, None)


@pytest.mark.parametrize("ai", [True, False], ids=["ai", "no-ai"])
def test_mail_while_suspended_waits_for_ai_and_card_until_restored(
    desk: tuple[Seat, Seat], ai: bool
) -> None:
    a, _ = desk
    slack_fake.workspace(TOKEN, "T0ALPHA", channels=(WORK,))
    with with_tenant(a.tenant):
        service.store_installation(a.tenant, team_id="T0ALPHA", bot_token=TOKEN)
        SlackChannels.objects.create(work_channel_id=WORK, work_channel_name="주문-접수")
        FlowSettings.objects.update(ai_enabled=ai)
    answer: dict[str, JSON] = {"f3": "견적", "f4": "견적서를 보내 드리겠습니다."}
    llm = FakeProvider().script(
        LlmResponse(
            text=json.dumps(answer), usage=Usage(input=40, output=10), model="m", json=answer
        )
    )
    posted = slack_fake.WORKSPACES[TOKEN].messages

    with llm_provider.override({"fake": llm}):
        _set(a, Tenant.Status.SUSPENDED, -1)
        assert _post(_mail(a)) == 200
        assert len(_cases(a)) == 1  # 건은 받는다
        _work(1)
        _work(190)
        assert (len(llm.requests), len(posted)) == (0, 0)

        _set(a, Tenant.Status.ACTIVE, 200)  # 카드 만료(2시간)가 지난 뒤
        _work(201)
        assert (len(llm.requests), len(posted)) == (int(ai), 1)

        _set(a, Tenant.Status.SUSPENDED, 202)
        _set(a, Tenant.Status.ACTIVE, 203)
        _work(204)
        assert (len(llm.requests), len(posted)) == (int(ai), 1)
