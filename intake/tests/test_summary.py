"""나뉜 메시지 요약은 날짜 줄이 아니라 거래처·품목부터(#34)."""

from sandcorp_kit.core.clock import FixedClock, use_clock

from accounts.testing import Seat
from orders.tests.test_confirm_box import BATCH, T0, _form, _load, _messages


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

    page = a.client.get(a.url()).content.decode()
    assert "선우길 · 상토 삼십포" in page  # 처리한 건 목록
    assert "2026년 4월 14일" not in page.split("선우길 · 상토 삼십포")[0].rsplit("<li>", 1)[-1]
    assert f"{second.draft['sender']} · {second.draft['text']}"[:40] in page  # 버림 목록
