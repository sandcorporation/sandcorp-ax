"""운영자가 테넌트의 흐름을 켜고 끄고, AI가 하지 않는 일과 월 AI 한도 값을 정한다."""

import pytest
from django.contrib.auth.models import User
from django.core.management import call_command
from django.test import Client
from sandcorp_kit.core.context import with_tenant

from accounts.testing import Seat
from intake.models import FlowSettings


def _operator() -> Client:
    client = Client()
    user = User.objects.create(username="ops@example.test", email="ops@example.test", is_staff=True)
    client.force_login(user)
    return client


def test_flow_off_closes_paste_only_for_that_tenant(two_tenants: tuple[Seat, Seat]) -> None:
    a, b = two_tenants
    ops = _operator()
    r = ops.post("/ops/tenants/alpha/flow/", {"ai_enabled": "on", "ai_skip": ["qty"]})
    assert r.status_code == 303
    with with_tenant(a.tenant):
        flow = FlowSettings.current("orders")
        assert (flow.enabled, flow.ai_enabled, flow.ai_skip) == (False, True, ["qty"])

    page = a.client.get(a.url("w/orders/"))
    assert "흐름이 꺼져 있습니다." in page.content.decode()
    assert a.client.post(a.url("w/orders/"), {"text": "[선우길] 상토 두포"}).status_code == 409
    assert "켜진 업무가 없습니다" in a.client.get(a.url()).content.decode()  # 키 없는 옛 주소
    assert a.client.post(a.url(), {"text": "[선우길] 상토 두포"}).status_code == 409
    assert "흐름이 꺼져 있습니다." not in b.client.get(b.url()).content.decode()

    ops.post("/ops/tenants/alpha/flow/orders/", {"enabled": "on"})
    assert "흐름이 꺼져 있습니다." not in a.client.get(a.url()).content.decode()


def test_flow_page_is_for_operators_only(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    assert a.client.get("/ops/tenants/alpha/flow/").status_code == 403
    assert a.client.post("/ops/tenants/alpha/flow/", {}).status_code == 403


def test_set_ai_limit_command_changes_the_shown_limit(two_tenants: tuple[Seat, Seat]) -> None:
    ops = _operator()
    call_command("set_ai_limit", "alpha", "2.5", "시험: 작은 가게")
    assert "$2.50" in ops.get("/ops/tenants/alpha/flow/").content.decode()
    assert "$2.50" not in ops.get("/ops/tenants/bravo/flow/").content.decode()


@pytest.mark.skip(reason="kit #331 기다림: 운영자가 웹에서 테넌트 한도 값을 쓰는 길")
def test_operator_sets_ai_limit_on_the_web(two_tenants: tuple[Seat, Seat]) -> None:
    ops = _operator()
    ops.post("/ops/tenants/alpha/flow/", {"enabled": "on", "limit_usd": "3"})
    assert "$3.00" in ops.get("/ops/tenants/alpha/flow/").content.decode()


def test_saving_a_flow_leaves_a_notice_with_focus_and_a_way_back(
    two_tenants: tuple[Seat, Seat],
) -> None:
    """저장 뒤 알림이 초점을 받고(#131-13), 테넌트 관리로 돌아갈 길이 있다(#272-7)."""
    ops = _operator()
    r = ops.post("/ops/tenants/alpha/flow/orders/", {"enabled": "on"})
    assert r.status_code == 303
    page = ops.get(r["Location"]).content.decode()
    assert 'role="status" tabindex="-1" data-focus><span>저장했습니다.</span>' in page
    assert 'href="/ops/tenants/"' in page
    assert "저장했습니다." not in ops.get(r["Location"]).content.decode()  # 한 번만


def test_members_page_says_nothing_about_ai_columns_when_ai_is_off(
    two_tenants: tuple[Seat, Seat],
) -> None:
    a, _ = two_tenants
    said = "모든 칸에 AI 가 후보를 냅니다"
    assert said in a.client.get(a.url("members/")).content.decode()  # 켜진 업무 · 빼는 칸 없음
    with with_tenant(a.tenant):
        FlowSettings.objects.update_or_create(flow="orders", defaults={"ai_enabled": False})
    page = a.client.get(a.url("members/")).content.decode()
    assert said not in page and "AI가 하지 않는 일" not in page
