"""업무 정의 허용 경로와 관리자 경로 고르기(#102): 시나리오 16, 이전 마이그레이션 앞뒤·롤백."""

from __future__ import annotations

import json
from collections.abc import Generator
from typing import Any

import pytest
from django.contrib.auth.models import User
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import Client
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.mailbox.testing import FakeProviders

from accounts.testing import Seat, seat
from conftest import Executor
from intake import slack_link
from intake.models import FlowDef, FlowSettings
from intake.tests.mailbox_kit import ASK, connect, line, providers, with_read
from intake.tests.slack_fake import FakeSlack
from mailgate.fake import FakeMailService

KEY = "quote_mail"
PAGE = "settings/flow/"
EDIT = f"/ops/tenants/alpha/defs/{KEY}/edit/"


@pytest.fixture(autouse=True)
def _slack() -> Generator[None]:
    old = slack_link.use(FakeSlack())
    yield
    slack_link.use(old)


@pytest.fixture
def fakes() -> Generator[FakeProviders]:
    with providers() as f:
        yield f


def _mailbox(who: Seat, fakes: FakeProviders) -> dict[str, str]:
    """`mailbox` 받기는 받기 범위가 있는 Outlook 연결·폴더를 골라야 저장된다(#103)."""
    connect(who, fakes)
    with_read(who, fakes)
    return {"mailbox": line(who).pk, "folder": ASK}


def _operator() -> Client:
    client = Client()
    user = User.objects.create(username="ops@example.test", email="ops@example.test", is_staff=True)
    client.force_login(user)
    return client


def _def(**extra: object) -> dict[str, object]:
    base: dict[str, object] = {
        "action": "save",
        "name": "견적 문의",
        "key": KEY,
        "source": "mail",
        "inlets": ["forward"],
        "target": "mail_reply",
        "outlets": ["ours"],
        "fid": ["f1"],
        "fname": ["보낸 곳"],
        "ftype": ["short"],
        "fvalues": [""],
    }
    return base | extra


def _panel(who: Seat) -> str:
    page = who.client.get(who.url(PAGE)).content.decode()
    start = page.index(f'aria-labelledby="ml-{KEY}-h"')
    return page[start : page.index("</section>", start)]


def _save_routes(who: Seat, **routes: str) -> Any:
    data = {"action": "mail_save", "flow": KEY, "inquiry": "help@example.com", "staff": ""}
    return who.client.post(who.url(PAGE), data | routes)


def _settings(who: Seat) -> FlowSettings:
    with with_tenant(who.tenant):
        return FlowSettings.current(KEY)


def test_scenario_16_admin_sees_only_allowed_routes(db: None, fakes: FakeProviders) -> None:
    admin = seat("alpha", role="admin")
    ops = _operator()
    assert ops.post("/ops/tenants/alpha/defs/new/", _def()).status_code == 303

    panel = _panel(admin)
    assert (
        'type="hidden" name="mail_route" value="forward"' in panel
    )  # 고를 길이 하나면 라디오가 아니다
    assert 'value="mailbox"' not in panel and "연결 메일함" not in panel
    assert (
        'type="hidden" name="reply_route" value="ours"' in panel and 'value="customer"' not in panel
    )
    r = _save_routes(admin, mail_route="mailbox")  # 허용되지 않은 길
    assert r.status_code == 400
    shown = r.content.decode()
    assert 'aria-describedby="ml-quote_mail-mail_route-m" aria-invalid="true"' in shown
    # 하나뿐인 길 상자가 오류의 초점 자리다
    assert 'ax-opt--one" tabindex="-1" data-focus><input type="hidden" name="mail_route"' in shown
    assert _settings(admin).mail_route == "forward"

    edit = _def(inlets=["forward", "mailbox"], outlets=["ours", "customer"])
    assert ops.post(EDIT, edit).status_code == 303
    panel = _panel(admin)
    assert 'value="mailbox"' in panel and 'value="customer"' in panel
    r = _save_routes(admin, mail_route="mailbox", reply_route="customer", **_mailbox(admin, fakes))
    assert r.status_code == 303
    s = _settings(admin)
    assert (s.mail_route, s.reply_route) == ("mailbox", "customer")


def test_mailbox_routes_skip_the_mail_service_check(
    db: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """메일함 길은 메일 서비스 연결과 상관없이 허용하고, 메일 서비스 길은 연결을 본다(#132)."""
    monkeypatch.setattr(FakeMailService, "connected_inlets", frozenset())
    monkeypatch.setattr(FakeMailService, "connected_outlets", frozenset())
    admin = seat("alpha", role="admin")
    ops = _operator()

    r = ops.post("/ops/tenants/alpha/defs/new/", _def())
    assert r.status_code == 400
    assert "자동 전달: 연결 안 됨" in r.content.decode()

    r = ops.post("/ops/tenants/alpha/defs/new/", _def(inlets=["mailbox"], outlets=["customer"]))
    assert r.status_code == 303
    with with_tenant(admin.tenant):
        d = FlowDef.objects.get(key=KEY)
    assert (d.inlets, d.outlets) == (["mailbox"], ["customer"])


def test_scenario_16_route_in_use_cannot_be_removed(db: None, fakes: FakeProviders) -> None:
    admin = seat("alpha", role="admin")
    ops = _operator()
    both = _def(inlets=["forward", "mailbox"], outlets=["ours", "customer"])
    ops.post("/ops/tenants/alpha/defs/new/", both)
    r = _save_routes(admin, mail_route="mailbox", reply_route="ours", **_mailbox(admin, fakes))
    assert r.status_code == 303

    r = ops.post(EDIT, _def(inlets=["forward"], outlets=["customer"]))
    page = r.content.decode()
    assert r.status_code == 400 and "고칠 칸 2개" in page
    assert 'aria-describedby="e-inlets"' in page and "「연결 메일함」 길은 관리자 설정이" in page
    assert (
        'aria-describedby="e-outlets"' in page and "「서비스 발송 주소」 길은 관리자 설정이" in page
    )

    # 받는 곳·보내는 곳을 붙여넣기·엑셀로 바꿔도 쓰는 길은 못 뺀다
    r = ops.post(EDIT, _def(source="paste", target="excel", inlets=[], outlets=[]))
    assert r.status_code == 400 and "「연결 메일함」 길은 관리자 설정이" in r.content.decode()
    with with_tenant(admin.tenant):
        assert FlowDef.objects.get().inlets == ["forward", "mailbox"]

    # 쓰지 않는 길은 뺄 수 있다
    assert ops.post(EDIT, _def(inlets=["mailbox"], outlets=["ours"])).status_code == 303
    assert 'value="forward"' not in _panel(admin)


@pytest.fixture
def at_0013(transactional_db: None) -> Generator[MigrationExecutor]:
    """뒤 마이그레이션(0014~) 왕복은 준비·뒷정리다 — 본문은 시험할 0012·0013 만 오간다."""
    tenant = Tenant.objects.create(slug="mig", name="mig")
    with with_tenant(tenant):
        FlowDef.objects.create(
            key="m", name="m", source="mail", target="mail_reply",
            inlets=["mailbox", "forward"], outlets=["customer"], fields=[],
        )  # fmt: skip
        FlowDef.objects.create(key="p", name="p", inlets=["forward"], fields=[])
        FlowSettings.objects.create(flow="m", mail_route="mailbox", reply_route="customer")
    Executor(connection).migrate([("intake", "0013_mail_routes")])
    executor = MigrationExecutor(connection)
    yield executor
    executor.loader.build_graph()
    executor.migrate(executor.loader.graph.leaf_nodes())  # 마지막 판까지(뒤 시험의 표)


def test_routes_migration_back_and_forward(at_0013: MigrationExecutor) -> None:
    """롤백: 허용 목록의 첫 길을 옛 칸에. 앞으로: 메일 정의 {forward}·{ours}, 설정 그 둘."""
    at_0013.migrate([("intake", "0012_drop_flow_settings_slack")])  # 0013_mail_routes 앞
    with connection.cursor() as c:
        c.execute("SELECT key, inlet, outlet FROM intake_flowdef ORDER BY key")
        assert c.fetchall() == [("m", "mailbox", "customer"), ("p", "", "")]

    at_0013.loader.build_graph()
    at_0013.migrate([("intake", "0013_mail_routes")])
    with connection.cursor() as c:
        c.execute("SELECT key, inlets, outlets FROM intake_flowdef ORDER BY key")
        got = [(k, json.loads(i), json.loads(o)) for k, i, o in c.fetchall()]
        assert got == [("m", ["forward"], ["ours"]), ("p", [], [])]
        c.execute("SELECT mail_route, reply_route FROM intake_flowsettings")
        assert c.fetchall() == [("forward", "ours")]
