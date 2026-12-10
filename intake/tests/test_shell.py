"""공통 틀: 권한 따라 메뉴, 건너뛰기 링크와 첫 초점, 한도 옆 이번 달 AI 비용."""

import re

from accounts.testing import Seat, seat


def _nav(page: str) -> list[str]:
    return re.findall(r'class="sc-sidenav-item" href="[^"]*" title="([^"]+)"', page)


def test_menu_lists_every_screen_the_member_can_open(two_tenants: tuple[Seat, Seat]) -> None:
    owner, _ = two_tenants
    staff = seat("alpha", role="staff")
    mine = _nav(staff.client.get(staff.url()).content.decode())
    assert mine == ["확인함", "쓰기 상태", "넘길 일", "배차표", "단가 확인 필요", "설정"]
    for href in re.findall(
        r'class="sc-sidenav-item" href="([^"]+)"', staff.client.get(staff.url()).content.decode()
    ):
        assert staff.client.get(href).status_code == 200, href  # 메뉴에 있는 곳은 다 열린다
    assert _nav(owner.client.get(owner.url()).content.decode())[-1] == "보고서"


def test_skip_link_and_focus_only_on_errors(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    page = a.client.get(a.url()).content.decode()
    assert page.index('href="#main"') < page.index("sc-sidenav")
    assert 'id="main" tabindex="-1"' in page and "autofocus" not in page
    bad = a.client.post(a.url(), {"text": ""})
    assert bad.status_code == 400 and "autofocus" in bad.content.decode()


def test_settings_show_this_month_ai_cost_next_to_the_limit(
    two_tenants: tuple[Seat, Seat],
) -> None:
    staff = seat("alpha", role="staff")
    page = staff.client.get(staff.url("members/")).content.decode()
    assert "<dt>이번 달 AI 비용</dt><dd>0.00 USD</dd>" in page
    assert page.index("한도") < page.index("이번 달 AI 비용")
