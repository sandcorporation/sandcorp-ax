"""장부 칸 맞춤 확인 둘이 겹쳐도 판 번호가 같지 않다(#227-2)."""

import threading
import time

import pytest
from django.db import connection, transaction
from sandcorp_kit.core.context import with_tenant

from accounts.testing import Seat
from connector import mapping
from connector.models import SheetBinding

pytestmark = pytest.mark.django_db(transaction=True)


def _choice(*columns: mapping.Column) -> mapping.Choice:
    return mapping.Choice("거래처", "customers", 1, "A", columns)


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


def test_two_confirms_at_once_get_different_versions(two_tenants: tuple[Seat, Seat]) -> None:
    """먼저 확인한 쪽이 커밋하기 전에 다른 확인이 들어와도 기다렸다가 다음 판을 쓴다.
    잠금을 빼면 둘 다 같은 옛 판을 읽어 번호가 같거나 둘째가 기다리지 않는다."""
    a, _ = two_tenants
    first = _choice(mapping.Column("B", "상호", "name"))
    second = _choice(mapping.Column("B", "상호", "name"), mapping.Column("C", "전화", "phone"))
    got: list[int] = []

    def other() -> None:
        try:
            with with_tenant(a.tenant):
                got.append(mapping.confirm([second], {"거래처"}, a.user))
        finally:
            connection.close()

    thread = threading.Thread(target=other)
    with with_tenant(a.tenant), transaction.atomic():
        mine = mapping.confirm([first], {"거래처"}, a.user)
        thread.start()
        waited = _blocked_by_me()
    thread.join(timeout=5)
    assert waited
    assert (mine, got) == (1, [2])
    with with_tenant(a.tenant):
        assert list(SheetBinding.objects.values_list("version", flat=True)) == [2]
