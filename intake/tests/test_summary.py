"""나뉜 메시지 요약은 날짜 줄이 아니라 거래처·품목부터(#34)."""

import pytest
from sandcorp_kit.core.clock import FixedClock, use_clock

from accounts.testing import Seat
from orders.tests.test_confirm_box import BATCH, T0, _form, _load, _messages

pytestmark = pytest.mark.usefixtures("recorded_drafts")


def test_split_message_summary_starts_with_who_and_what(
    two_tenants: tuple[Seat, Seat],
) -> None:
    a, _ = two_tenants
    _load(a)
    with use_clock(FixedClock(T0)):
        a.client.post(a.url(), {"text": BATCH})
        first, second, _ = _messages(a)
        a.client.post(a.url(f"m/{first.id}/"), _form(first))
        a.client.post(a.url(f"m/{second.id}/"), {"action": "skip"})

    with use_clock(FixedClock(T0)):
        writes = a.client.get(a.url("writes/")).content.decode()  # 처리한 건 목록
    done = writes.split('ax-wrow-who">', 1)[1].split("</li>", 1)[0]
    assert done.startswith("선우길</span>") and "상토" in done and "2026년" not in done

    page = a.client.get(a.url()).content.decode()  # 버림 목록
    dropped = page.split('aria-label="버린 건">', 1)[1].split("</li>", 1)[0]
    assert f'ax-struck">{second.draft["sender"]}</span> · ' in dropped and "2026년" not in dropped
