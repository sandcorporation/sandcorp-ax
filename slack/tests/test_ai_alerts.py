"""AI 한도 Slack 알림과 운영자 실패 숫자 — kit 가짜 Slack 으로(시나리오 11·13, #82).

80%(사용 기록 때)·100%(기존 한도 메일과 함께)를 관리자 채널에 달마다 각 한 번. 관리자 채널이
비면 메일만. 버린 카드 알림 수는 운영자 테넌트 화면에 최근 24시간 창으로 나온다.
"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Generator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from django.contrib.auth.models import User
from django.core import mail
from django.db import connection, transaction
from django.test import Client, RequestFactory
from sandcorp_kit.ai.providers import FakeProvider
from sandcorp_kit.ai.slots import llm_provider
from sandcorp_kit.ai.usage import MONTHLY_COST_RULE
from sandcorp_kit.core import worker
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.core.tenancy import session_principal
from sandcorp_kit.perm.effective import with_scopes
from sandcorp_kit.slack import fake, service
from sandcorp_kit.slack.models import SlackCard
from sandcorp_kit.usage.limits import set_limit

from accounts.money import LIMIT_STOPS
from accounts.testing import Seat, seat
from intake import ai as intake_ai
from intake.models import LedgerEntry
from orders import reference
from slack import cards
from slack.cards import LIMIT
from slack.models import SlackChannels

DATA = Path(__file__).parents[2] / "orders" / "tests" / "data" / "reference.json"
T0 = datetime(2026, 4, 14, 0, 0, tzinfo=UTC)
TOKEN = "xoxb-T0ALPHA"
WORK = "C0WORK"
ADMIN = "C0ADMIN"
ASKS = (
    "--------------- 2026년 4월 14일 화요일 ---------------\n[모르는이] [오전 9:00] 상토 좀 보내줘"
)


@pytest.fixture(autouse=True)
def _fake() -> Generator[None]:
    fake.reset()
    yield
    fake.reset()


def _principal(s: Seat) -> Principal:
    request = RequestFactory().get(s.url())
    request.user = s.user
    found = session_principal(request)
    assert found is not None
    return with_scopes(found)


def _connect(s: Seat, *, admin: str = ADMIN) -> None:
    fake.workspace(TOKEN, "T0ALPHA", channels=(WORK, ADMIN))
    with with_tenant(s.tenant):
        reference.replace(json.loads(DATA.read_text()))
        service.store_installation(s.tenant, team_id="T0ALPHA", bot_token=TOKEN)
        SlackChannels.objects.create(
            work_channel_id=WORK, work_channel_name="주문-접수", admin_channel_id=admin
        )
        # 1 USD
        set_limit(_principal(s), MONTHLY_COST_RULE, limit=1_000_000, reason="시험: 한도")


@pytest.fixture
def a(db: None) -> Seat:
    s = seat("alpha")
    _connect(s)
    return s


def _at(minutes: float) -> FixedClock:
    return FixedClock(T0 + timedelta(minutes=minutes))


def _work(at: float = 1) -> None:
    with use_clock(_at(at)):
        worker.run_once("test")


def _spent(s: Seat, usd: str, at: datetime) -> None:
    """사용 기록 하나(AI 후보 비용) — 80% 는 기록 때 계산한다."""
    with with_tenant(s.tenant), use_clock(FixedClock(at)):
        LedgerEntry.objects.create(
            at=at, action=LedgerEntry.Action.AI_SUGGESTED, data={"cost_usd": usd}
        )
        intake_ai.usage_recorded(at)


def _admin_texts() -> list[str]:
    return [m.text for (ch, _), m in fake.WORKSPACES[TOKEN].messages.items() if ch == ADMIN]


def test_near_limit_goes_once_a_month(a: Seat) -> None:
    _spent(a, "0.50", T0)
    _work()
    assert _admin_texts() == []  # 50% — 아직
    _spent(a, "0.30", T0)
    _spent(a, "0.05", T0)
    _work(2)
    assert _admin_texts() == ["월 AI 사용 80% · 2026-04"]  # 두 번 넘어도 한 번
    (card,) = [m for (ch, _), m in fake.WORKSPACES[TOKEN].messages.items() if ch == ADMIN]
    section, actions = card.blocks
    assert "이번 달 AI 비용 $0.85 · 한도 $1.00" in json.dumps(section, ensure_ascii=False)
    assert str(actions["elements"][0]["url"]).endswith("/t/alpha/members/")  # type: ignore[index]
    may = datetime(2026, 5, 2, tzinfo=UTC)
    _spent(a, "0.79", may)
    with use_clock(FixedClock(may)):
        worker.run_once("test")
    assert len(_admin_texts()) == 1  # 새 달은 그달 사용으로 센다
    _spent(a, "0.01", may)
    with use_clock(FixedClock(may + timedelta(minutes=1))):
        worker.run_once("test")
    assert _admin_texts() == ["월 AI 사용 80% · 2026-04", "월 AI 사용 80% · 2026-05"]


def test_over_limit_goes_with_the_mail_once_a_month(a: Seat) -> None:
    with with_tenant(a.tenant):
        set_limit(_principal(a), MONTHLY_COST_RULE, limit=100, reason="시험: 작은 한도")
    for minute in (0, 10):
        with use_clock(_at(minute)), llm_provider.override({"fake": FakeProvider()}):
            assert a.client.post(a.url(), {"text": ASKS}).status_code == 303
            worker.run_once("test")
    _work(20)
    assert len(mail.outbox) == 1
    assert LIMIT_STOPS in mail.outbox[0].body
    assert _admin_texts() == ["월 AI 한도를 넘었습니다 · 2026-04"]
    work = [m for (ch, _), m in fake.WORKSPACES[TOKEN].messages.items() if ch == WORK]
    assert all("한도" not in m.text for m in work)


def test_no_admin_channel_means_mail_only(db: None) -> None:
    s = seat("alpha")
    _connect(s, admin="")
    with with_tenant(s.tenant):
        set_limit(_principal(s), MONTHLY_COST_RULE, limit=100, reason="시험: 작은 한도")
    with use_clock(_at(0)), llm_provider.override({"fake": FakeProvider()}):
        assert s.client.post(s.url(), {"text": ASKS}).status_code == 303
        worker.run_once("test")
    _spent(s, "0.90", T0)
    _work(5)
    assert len(mail.outbox) == 1
    assert _admin_texts() == []
    with with_tenant(s.tenant):
        assert not SlackCard.objects.filter(target_kind=LIMIT).exists()


def _operator() -> Client:
    client = Client()
    user = User.objects.create(username="ops@example.test", email="ops@example.test", is_staff=True)
    client.force_login(user)
    return client


def _failed(page: str) -> str:
    return page.split("<dt>Slack 알림 실패</dt><dd>", 1)[1].split("</dd>", 1)[0]


def _expired(at: datetime, target: str) -> None:
    """문맥 테넌트에 만료로 버린 카드 줄 하나(kit 가 `CARD_EXPIRES_AFTER` 로 쓰는 칸)."""
    installation = service.connected_installation()
    SlackCard.objects.create(
        installation=installation,
        target_kind=LIMIT,
        target_id=target,
        channel=ADMIN,
        expired_at=at,
    )


def test_operator_sees_dropped_alerts_in_last_24_hours(a: Seat) -> None:
    b = seat("bravo")
    with with_tenant(a.tenant):
        for hours in (30, 20, 1):
            _expired(T0 - timedelta(hours=hours), f"x{hours}")
        SlackCard.objects.create(  # 올라간 카드는 세지 않는다
            installation=service.connected_installation(),
            target_kind=LIMIT,
            target_id="up",
            channel=ADMIN,
            ts="1.1",
            posted_at=T0,
        )
    fake.workspace("xoxb-T0BRAVO", "T0BRAVO", channels=(ADMIN,))
    with with_tenant(b.tenant):
        service.store_installation(b.tenant, team_id="T0BRAVO", bot_token="xoxb-T0BRAVO")
        _expired(T0, "y")
    ops = _operator()
    with use_clock(FixedClock(T0)):
        page = ops.get("/ops/tenants/alpha/flow/").content.decode()
    assert _failed(page) == "2(최근 24시간)"
    with use_clock(FixedClock(T0 + timedelta(hours=23))):
        page = ops.get("/ops/tenants/alpha/flow/").content.decode()
    assert _failed(page) == "1(최근 24시간)"


def test_operator_counts_posts_that_ended_dead_at_once(db: None) -> None:
    """앱이 쫓겨나거나 채널이 없어져 kit 가 바로 dead 로 끝낸 게시도 센다(#115-2)."""
    s = seat("alpha")
    _connect(s, admin="C0GONE")  # 작업 공간에 없는 채널 → channel_not_found
    with with_tenant(s.tenant), use_clock(_at(0)):
        cards.post_limit(80, "2026-04")
    _work()
    ops = _operator()
    with use_clock(_at(60)):
        page = ops.get("/ops/tenants/alpha/flow/").content.decode()
    assert _failed(page) == "1(최근 24시간)"


def _blocked_by_me(deadline: float = 3.0) -> bool:
    """다른 연결이 이 연결의 잠금을 기다리기 시작하는 사건을 기다린다."""
    end = time.monotonic() + deadline
    with connection.cursor() as c:
        while time.monotonic() < end:
            c.execute(
                "SELECT EXISTS (SELECT 1 FROM pg_locks WHERE NOT granted"
                " AND pg_backend_pid() = ANY(pg_blocking_pids(pid)))"
            )
            if c.fetchone()[0]:
                return True
    return False


@pytest.mark.django_db(transaction=True)
def test_two_limit_posts_at_once_make_one_card() -> None:
    """한 쪽이 넣는 중에 다른 쪽이 같은 달·퍼센트를 넣으려 하면 잠금에서 기다렸다 보고 그만둔다."""
    s = seat("alpha")
    _connect(s)

    def other() -> None:
        try:
            with with_tenant(s.tenant):
                cards.post_limit(80, "2026-04")
        finally:
            connection.close()

    thread = threading.Thread(target=other)
    with with_tenant(s.tenant), transaction.atomic():
        cards.post_limit(80, "2026-04")
        thread.start()
        waited = _blocked_by_me()
    thread.join(timeout=5)
    assert waited, "둘째가 잠금을 기다리지 않았다"
    with with_tenant(s.tenant):
        assert (
            SlackCard.objects.filter(target_kind=cards.LIMIT, target_id="2026-04:80").count() == 1
        )
