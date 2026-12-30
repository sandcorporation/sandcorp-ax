"""DB 업무 정의와 등록부: 정의 화면(시나리오 1), 두 업무 나란히(시나리오 14), 마이그레이션."""

import re
from collections.abc import Generator

import pytest
from django.contrib.auth.models import User
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import Client
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Tenant

from accounts.testing import Seat
from conftest import Executor
from intake import flows
from intake.models import FlowDef, FlowSettings, Message
from mailgate.models import InboundAddress


def _operator() -> Client:
    client = Client()
    user = User.objects.create(username="ops@example.test", email="ops@example.test", is_staff=True)
    client.force_login(user)
    return client


def _post(**extra: object) -> dict[str, object]:
    base: dict[str, object] = {
        "action": "save",
        "name": "견적 문의",
        "key": "quote_mail",
        "source": "mail",
        "inlets": ["forward"],
        "target": "mail_reply",
        "outlets": ["ours"],
        "fid": ["", ""],
        "fname": ["보낸 곳", "분류"],
        "ftype": ["short", "list"],
        "fvalues": ["", "견적, 재고"],
        "ai": "메일에서 보낸 곳과 분류를 고른다.",
    }
    return base | extra


def test_operator_defines_a_flow_saved_off_with_an_inbound_address(
    two_tenants: tuple[Seat, Seat],
) -> None:
    a, b = two_tenants
    ops = _operator()
    page = ops.get("/ops/tenants/alpha/defs/new/").content.decode()
    assert "연결 안 됨" not in page  # 메일함 길은 메일 서비스 연결을 보지 않는다(#132)

    r = ops.post("/ops/tenants/alpha/defs/new/", _post())
    assert r.status_code == 303 and r["Location"] == "/ops/tenants/alpha/defs/quote_mail/"
    saved = ops.get(r["Location"]).content.decode()
    assert "저장했습니다." in saved
    with with_tenant(a.tenant):
        d = FlowDef.objects.get()
        assert [f["id"] for f in d.fields] == ["f1", "f2"]
        assert d.fields[1]["values"] == ["견적", "재고"]
        s = FlowSettings.current("quote_mail")
        assert s.enabled is False  # 저장은 꺼진 채로
        assert (d.inlets, d.outlets, s.mail_route, s.reply_route) == (
            ["forward"],
            ["ours"],
            "forward",
            "ours",
        )
        address = InboundAddress.objects.get(flow="quote_mail").address
    assert re.fullmatch(r"alpha-[a-z0-9]{8}@in\.example\.test", address)
    assert address in saved
    with with_tenant(b.tenant):
        assert not FlowDef.objects.exists()
    assert ops.get("/ops/tenants/bravo/defs/quote_mail/").status_code == 404
    assert a.client.get("/ops/tenants/alpha/defs/new/").status_code in (302, 403, 404)


def test_definition_errors_point_at_their_fields(two_tenants: tuple[Seat, Seat]) -> None:
    ops = _operator()
    bad = _post(
        key="orders",
        inlets=["imap"],
        fname=["보낸 곳", "보낸 곳"],
        fvalues=["", ""],
    )
    r = ops.post("/ops/tenants/alpha/defs/new/", bad)
    page = r.content.decode()
    assert r.status_code == 400 and "고칠 칸 4개" in page
    assert 'aria-describedby="e-key"' in page and "「orders」는 코드 업무" in page
    assert 'aria-describedby="e-inlets"' in page and "고를 수 없는 길입니다." in page
    assert 'aria-describedby="e-fn1"' in page  # 둘째 칸 이름 겹침
    for spot in ("d-key", "f-inlets", "fn1", "fv1"):  # 오류 요약이 틀린 칸으로 잇는다(#131-14)
        assert f'<a class="ax-link" href="#{spot}">' in page and f'id="{spot}"' in page
    assert 'aria-invalid="true" aria-describedby="e-fv1"' not in page
    assert 'aria-describedby="e-fv1" aria-invalid="true"' in page  # 값 목록 비었음
    with with_tenant(two_tenants[0].tenant):
        assert not FlowDef.objects.exists()

    ops.post("/ops/tenants/alpha/defs/new/", _post())
    r = ops.post("/ops/tenants/alpha/defs/new/", _post())  # 같은 키 다시
    assert r.status_code == 400 and "키를 이미 씁니다" in r.content.decode()


def test_edit_applies_only_to_later_items(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    ops = _operator()
    ops.post("/ops/tenants/alpha/defs/new/", _post(source="paste", target="excel"))
    with with_tenant(a.tenant):
        FlowSettings.objects.filter(flow="quote_mail").update(enabled=True, ai_enabled=False)
    assert a.client.post(a.url("w/quote_mail/"), {"text": "한빛상사 견적"}).status_code == 303

    edit = _post(source="paste", target="excel", fid=["f1", "f2", ""])
    edit |= {"fname": ["보낸 곳", "분류", "납기"], "ftype": ["short", "list", "short"]}
    edit |= {"fvalues": ["", "견적, 재고", ""]}
    r = ops.post("/ops/tenants/alpha/defs/quote_mail/edit/", edit)
    assert r.status_code == 303
    assert a.client.post(a.url("w/quote_mail/"), {"text": "두번째"}).status_code == 303
    with with_tenant(a.tenant):
        first, second = Message.objects.order_by("paste__pasted_at", "pk")
        assert [f.label for f in flows.for_paste(first.paste).fields] == ["보낸 곳", "분류"]
        assert [f.label for f in flows.for_paste(second.paste).fields][-1] == "납기"


def test_registry_lookup_is_per_tenant(two_tenants: tuple[Seat, Seat]) -> None:
    a, b = two_tenants
    with with_tenant(a.tenant):
        FlowDef.objects.create(key="quotes", name="견적", fields=[])
        FlowSettings.objects.create(flow="quotes", enabled=True)
        assert [f.key for f in flows.available()] == ["orders", "quotes"]
    assert a.client.get(a.url("w/nope/")).status_code == 404
    assert b.client.get(b.url("w/quotes/")).status_code == 404
    with with_tenant(b.tenant):
        assert [f.key for f in flows.available()] == ["orders"]
        with pytest.raises(flows.Unknown):
            flows.find("quotes")


def test_two_flows_side_by_side(two_tenants: tuple[Seat, Seat]) -> None:
    """시나리오 14: 업무가 둘이면 메뉴에 「업무」 무리, 확인할 건·쓰기 상태는 업무마다."""
    a, b = two_tenants
    with with_tenant(a.tenant):
        fields = [{"id": "f1", "name": "품목", "type": "short", "values": []}]
        FlowDef.objects.create(key="quotes", name="견적 요청", target="excel", fields=fields)
        FlowSettings.objects.create(flow="quotes", enabled=True, ai_enabled=False)
    assert a.client.post(a.url("w/quotes/"), {"text": "관수 호스"}).status_code == 303

    quotes = a.client.get(a.url("w/quotes/")).content.decode()
    nav = quotes[quotes.index('aria-label="주요 메뉴"') : quotes.index("</nav>")]
    assert '<p class="sc-sidenav-heading">업무</p>' in nav
    assert f'href="{a.url("w/orders/")}" title="주문">' in nav
    assert f'href="{a.url("w/quotes/")}" title="견적 요청" aria-current="page"' in nav
    assert "관수 호스" in quotes
    orders = a.client.get(a.url("w/orders/")).content.decode()
    assert "관수 호스" not in orders and "확인할 주문이 없습니다" in orders
    assert a.client.get(a.url("w/quotes/writes/")).status_code == 200
    assert "견적 요청" not in b.client.get(b.url()).content.decode()


@pytest.fixture
def at_0008(transactional_db: None) -> Generator[MigrationExecutor]:
    """뒤 마이그레이션(0009~) 왕복은 준비·뒷정리다 — 본문은 시험할 0007·0008 만 오간다."""
    tenant = Tenant.objects.create(slug="mig", name="mig")
    with with_tenant(tenant):
        FlowSettings.objects.create(flow="quotes", enabled=False)
        FlowSettings.objects.create(flow="orders", enabled=True)
    Executor(connection).migrate([("intake", "0008_flow_settings_flow_unique")])
    executor = MigrationExecutor(connection)
    yield executor
    executor.loader.build_graph()
    executor.migrate(executor.loader.graph.leaf_nodes())  # 마지막 판까지(뒤 시험의 표)


def test_flow_settings_unique_per_flow_rolls_back_and_forward(at_0008: MigrationExecutor) -> None:
    """롤백은 테넌트마다 켜진 줄 하나만, 다시 앞으로는 빈 흐름이 주문으로."""
    at_0008.migrate([("intake", "0006_flow_defs")])
    with connection.cursor() as c:
        c.execute("SELECT flow FROM intake_flowsettings")
        assert c.fetchall() == [("orders",)]
        c.execute("UPDATE intake_flowsettings SET flow = ''")  # 고른 흐름이 없던 옛 줄
    at_0008.loader.build_graph()
    at_0008.migrate([("intake", "0008_flow_settings_flow_unique")])
    with connection.cursor() as c:
        c.execute("SELECT flow FROM intake_flowsettings")
        assert c.fetchall() == [("orders",)]
