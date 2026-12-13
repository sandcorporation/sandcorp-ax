"""공통 틀: 회사 전환 목록, 아래 탭, 연결 상태 점, 오류 화면 하나(_state.html)."""

import re

import pytest
from django.contrib.auth.models import User
from django.test import Client
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Membership, Tenant

from accounts import members
from accounts.models import Invite
from accounts.testing import Seat, seat
from intake.models import FlowDef, FlowSettings

PAGE = {"Accept": "text/html"}


def _org(page: str) -> str:
    """회사 전환 팝업 안쪽(없으면 빈 글)."""
    start = page.find('<details class="ax-pop ax-org">')
    return page[start : page.index("</details>", start)] if start >= 0 else ""


def _join(user: User, slug: str) -> Tenant:
    tenant = Tenant.objects.filter(slug=slug).first() or Tenant.objects.create(
        slug=slug, name=f"{slug} 상사"
    )
    with with_tenant(tenant):
        invite = Invite.objects.create(email=user.email, role=Invite.Role.STAFF)
    members.accept(invite, user)
    return tenant


def test_one_company_shows_name_only(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    page = a.client.get(a.url()).content.decode()
    assert _org(page) == ""
    assert '<div class="sc-sidenav-org">' in page and "alpha 상사" in page


@pytest.mark.django_db
def test_several_companies_list_only_my_active_ones() -> None:
    a = seat("alpha")
    mine = _join(a.user, "bravo")
    gone = _join(a.user, "gone")
    Tenant.objects.filter(pk=gone.pk).update(status=Tenant.Status.SUSPENDED)
    seat("other")  # 내 회사가 아니다
    off = _join(a.user, "off")
    Membership.objects.filter(user_id=a.user.pk, tenant=off).update(
        status=Membership.Status.DISABLED
    )
    org = _org(a.client.get(a.url()).content.decode())
    links = re.findall(r'<a class="ax-pop-item" href="([^"]+)"( aria-current="true")?', org)
    assert links[:2] == [(a.url(), ' aria-current="true"'), (f"/t/{mine.slug}/", "")]
    for hidden in ("gone 상사", "off 상사", "other 상사"):
        assert hidden not in org


def test_menu_has_no_dispatch_for_a_flow_without_it(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    with with_tenant(a.tenant):
        FlowDef.objects.create(key="quotes", name="견적 요청", target="excel", fields=[])
        FlowSettings.objects.create(flow="quotes", enabled=True, ai_enabled=False)
    orders = a.client.get(a.url("w/orders/")).content.decode()
    quotes = a.client.get(a.url("w/quotes/")).content.decode()
    assert 'title="배차표"' in orders
    assert 'title="배차표"' not in quotes


def test_bottom_tabs_are_three_links_and_more(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    page = a.client.get(a.url()).content.decode()
    tabs = page[
        page.index('<nav class="ax-tabs"') : page.index("</nav>", page.index('class="ax-tabs"'))
    ]
    assert len(re.findall(r'<a class="ax-tab"', tabs)) == 3
    assert tabs.count('class="ax-tab"') == 4 and "더보기" in tabs
    assert 'aria-current="page"' in tabs  # 지금 쪽


def test_helper_status_is_a_dot_with_a_name(two_tenants: tuple[Seat, Seat]) -> None:
    from connector.models import Helper

    a, _ = two_tenants
    page = a.client.get(a.url()).content.decode()
    assert "ax-status" not in page  # 도우미를 본 적 없으면 배지 없음
    with with_tenant(a.tenant):
        Helper.objects.create(client_id="pc", seen_at=now())
    page = a.client.get(a.url()).content.decode()
    assert 'class="ax-status-dot" aria-hidden="true"' in page
    assert '<span class="ax-status-text">연결 도우미 연결됨</span>' in page


@pytest.mark.django_db
def test_four_error_screens_share_one_state_frame(client: Client) -> None:
    from django.test import RequestFactory

    from web import views

    request = RequestFactory().get("/")
    blocked = client.get("/t/alpha/", headers=PAGE)  # 막힘(로그인 필요)
    shown = {
        "403": views.forbidden(request, PermissionError()).content.decode(),
        "404": client.get("/no-such-page/").content.decode(),
        "500": views.server_error(request).content.decode(),
        "blocked": blocked.content.decode(),
    }
    for name, body in shown.items():
        code = str(blocked.status_code) if name == "blocked" else name  # 번호는 상태 코드
        assert f'<span class="ax-state-code ax-mono" aria-hidden="true">{code}</span>' in body
        assert body.count('class="sc-btn') == 2  # 단추 둘
        assert "<h1" in body
        assert ('role="alert"' in body) == (name != "blocked")  # 막힘은 낭독기가 먼저 읽지 않는다
    assert 'data-blocked="unauthenticated"' in shown["blocked"]
    assert "ax-state--neutral" in shown["blocked"]
    assert "AX 에 없는 주소입니다." in shown["404"]
    assert "ax-state--neutral" in shown["404"] and "ax-state--danger" in shown["403"]
    assert 'href="">다시 시도</a>' in shown["500"]
