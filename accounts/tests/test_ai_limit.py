"""설정의 월 AI 한도: 관리자 변경 → 감사 행·신호·다음 AI 호출에 새 한도. 직원·다른 테넌트 거절."""

from collections.abc import Iterator
from typing import Any

import pytest
from sandcorp_kit.ai.providers import FakeProvider
from sandcorp_kit.ai.usage import MONTHLY_COST_RULE
from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.usage.limits import effective
from sandcorp_kit.usage.signals import limit_changed

from accounts.models import Invite
from accounts.money import LIMIT_STOPS
from accounts.testing import Seat, seat
from intake.models import LedgerEntry
from orders.tests.test_confirm_box import _load
from orders.tests.test_intake_read import SUN, _post, _sun_case, _two_lines, _work


def _paste(s: Seat, fake: FakeProvider) -> None:
    """붙여넣고 건 읽기·품목 읽기 일감까지."""
    _post(s, fake, SUN)
    _work(fake)
    _work(fake)


def _ledger(s: Seat, action: str) -> list[LedgerEntry]:
    with with_tenant(s.tenant):
        return list(LedgerEntry.objects.filter(action=action))


def _usd(s: Seat) -> int:
    with with_tenant(s.tenant):
        return effective(MONTHLY_COST_RULE).rule.limit


def _change(s: Seat, usd: str, version: int, reason: str = "이번 달 예산") -> Any:
    data = {"action": "limit", "usd": usd, "reason": reason, "version": str(version)}
    return s.client.post(s.url("members/"), data, HTTP_ACCEPT="text/html")


@pytest.fixture
def signals() -> Iterator[list[dict[str, object]]]:
    got: list[dict[str, object]] = []

    def receive(**kwargs: object) -> None:
        got.append(kwargs)

    limit_changed.connect(receive, weak=False)
    yield got
    limit_changed.disconnect(receive)


def test_admin_changes_limit_and_next_ai_call_uses_it(
    two_tenants: tuple[Seat, Seat], signals: list[dict[str, object]]
) -> None:
    a, b = two_tenants
    admin = seat("alpha", role=Invite.Role.ADMIN)
    page = admin.client.get(admin.url("members/")).content.decode()
    assert 'aria-label="월 AI 한도 바꾸기"' in page and 'name="version" value="0"' in page

    r = _change(admin, "0", 0)
    assert r.status_code == 303
    assert "월 AI 한도를 $0.00 로 바꿨습니다." in admin.client.get(r["Location"]).content.decode()
    assert _usd(a) == 0
    assert _usd(b) > 0  # 다른 테넌트 값은 그대로
    (event,) = AuditEvent.objects.filter(action="usage.limit.changed")
    assert event.tenant_id == a.tenant.pk
    assert event.actor_sub and event.via == "web"
    assert event.changes["limit"][1] == 0
    assert event.meta["reason"] == "이번 달 예산"
    assert len(signals) == 1 and signals[0]["rule"] == MONTHLY_COST_RULE

    # 다음 AI 호출부터 새 한도 — 0 이면 부르지 않는다.
    _load(a)
    fake = FakeProvider()
    _paste(a, fake)
    assert fake.requests == []
    assert len(_ledger(a, LedgerEntry.Action.AI_LIMITED)) == 1

    # 다시 올리면 다음 호출은 부른다.
    assert _change(admin, "5", 1, "다시 올림").status_code == 303
    assert _usd(a) == 5_000_000
    fake = FakeProvider().script(_sun_case(), _two_lines())
    _paste(a, fake)
    assert len(fake.requests) == 2


def test_stale_version_is_refused_without_writing(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    assert _change(a, "3", 0).status_code == 303
    r = _change(a, "7", 0)  # 그새 바뀐 판
    assert r.status_code == 400
    body = r.content.decode()
    assert "그새 다른 사람이 한도를 바꿨습니다" in body and 'name="version" value="1"' in body
    assert _usd(a) == 3_000_000
    bad = _change(a, "-1", 1, "")
    assert bad.status_code == 400 and 'aria-invalid="true"' in bad.content.decode()
    assert AuditEvent.objects.filter(action="usage.limit.changed").count() == 1


def test_staff_and_other_tenant_cannot_change(
    two_tenants: tuple[Seat, Seat], signals: list[dict[str, object]]
) -> None:
    a, b = two_tenants
    before = _usd(a)
    staff = seat("alpha", role=Invite.Role.STAFF)
    assert _change(staff, "0", 0).status_code == 403
    assert (
        b.client.post(  # 다른 테넌트 소유자가 alpha 주소로
            a.url("members/"), {"action": "limit", "usd": "0", "reason": "x", "version": "0"}
        ).status_code
        == 403
    )
    assert _usd(a) == before
    assert signals == []
    assert not AuditEvent.objects.filter(action="usage.limit.changed").exists()


def test_limit_banner_follows_current_limit(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    admin = seat("alpha", role=Invite.Role.ADMIN)
    banner = "월 AI 한도를 넘었습니다."
    _change(admin, "0", 0)
    _load(a)
    _paste(a, FakeProvider())
    page = a.client.get(a.url()).content.decode()
    assert banner in page and LIMIT_STOPS in page

    # 올리면 바로 사라지고, 다음 붙여넣기는 AI 를 부른다.
    _change(admin, "30", 1, "다시 올림")
    assert banner not in a.client.get(a.url()).content.decode()
    fake = FakeProvider().script(_sun_case(), _two_lines())
    _paste(a, fake)
    assert len(fake.requests) == 2
    assert banner not in a.client.get(a.url()).content.decode()

    # 이번 달 비용 아래로 내리면 다시 뜬다.
    with with_tenant(a.tenant):
        LedgerEntry.objects.create(action=LedgerEntry.Action.AI_SUGGESTED, data={"cost_usd": "2"})
    _change(admin, "1", 2, "줄임")
    assert banner in a.client.get(a.url()).content.decode()
