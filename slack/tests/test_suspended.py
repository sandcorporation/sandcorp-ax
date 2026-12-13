"""정지한 테넌트(명세 S13): Slack 단추는 거절하고, 보낼 함은 되살릴 때까지 내보내지 않는다."""

from __future__ import annotations

import functools

import pytest
from sandcorp_kit.core.clock import use_clock
from sandcorp_kit.core.errors import Transient
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.slack import fake

from accounts import tenants
from accounts.testing import Seat
from slack.tests.test_buttons import _cards_up, _fake, _press, _said, _unchanged, a
from slack.tests.test_cards import _at, _paste, _posted, _work

pytestmark = pytest.mark.usefixtures("_fake", "recorded_drafts")

__all__ = ["_fake", "a"]


def _set(who: Seat, status: Tenant.Status, minutes: float = 2) -> None:
    with use_clock(_at(minutes)):
        tenants.set_status(who.tenant, status, None)


def test_button_press_while_suspended_is_refused_to_the_presser(a: Seat) -> None:
    first, _ = _cards_up(a)
    _set(a, Tenant.Status.SUSPENDED)

    assert _press(a, first, "confirm") == 200
    _unchanged(a, first)
    assert _said() == ["정지된 회사라 처리하지 않았습니다."]
    assert _press(a, first, "hold", at=4) == 200
    _unchanged(a, first)


def test_outbox_waits_while_suspended_and_goes_out_after_restore(a: Seat) -> None:
    _paste(a)  # 카드 게시가 보낼 함에 쌓였고 아직 나가지 않았다
    _set(a, Tenant.Status.SUSPENDED, 0.5)
    _work(1)
    _work(30)
    assert _posted() == []

    _set(a, Tenant.Status.ACTIVE, 200)  # 카드 만료(2시간)가 지난 뒤
    _work(201)
    assert len(_posted()) == 2


def test_retry_of_a_row_in_flight_at_suspension_waits_too(
    a: Seat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """보내는 중에 정지됐고 그 보내기가 실패해 다시 대기가 된 줄도 나가지 않는다."""
    _paste(a)
    post = fake.FakeSlackApi.post_message

    # 키트는 첫 해석 때의 서명 검사를 프로세스 끝까지 기억한다 — 서명이 다르면, 이 시험이 먼저 돈
    # 판(CI 는 무작위 순서)에서 뒤의 Slack 시험이 모두 AdapterMismatch 로 실패한다.
    @functools.wraps(post)
    def suspend_then_fail(*args: object) -> str:
        monkeypatch.setattr(fake.FakeSlackApi, "post_message", post)
        _set(a, Tenant.Status.SUSPENDED, 1)
        raise Transient("ratelimited")

    monkeypatch.setattr(fake.FakeSlackApi, "post_message", suspend_then_fail)
    _work(1)
    sent = len(_posted())  # 같은 바퀴에 이미 집은 다른 줄
    _work(30)
    assert len(_posted()) == sent
