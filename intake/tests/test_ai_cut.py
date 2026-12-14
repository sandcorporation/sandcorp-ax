"""worker 가 끊긴 때의 AI 후보 저장(#469)과 한도 메일(#470). 끊김은 그 자리에서 `Interrupted`."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import pytest
from django.core import mail
from django.core.mail.backends.locmem import EmailBackend
from django.test import RequestFactory
from sandcorp_kit.ai.llm import JSON, LlmResponse, Usage
from sandcorp_kit.ai.providers import FakeProvider
from sandcorp_kit.ai.slots import llm_provider
from sandcorp_kit.ai.usage import MONTHLY_COST_RULE
from sandcorp_kit.core import shutdown, worker
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.tenancy import session_principal
from sandcorp_kit.perm.effective import with_scopes
from sandcorp_kit.usage.limits import set_limit

from accounts.testing import Seat
from intake import ai as intake_ai
from intake.models import LedgerEntry, Message
from intake.tests.test_mail_in import _cases, _mail, _post, desk
from orders.tests.test_confirm_box import _load
from orders.tests.test_intake_read import SUN
from orders.tests.test_intake_read import _post as _paste

__all__ = ["desk"]

ANSWER: dict[str, JSON] = {"f3": "견적", "f4": "견적서를 보내 드리겠습니다."}


def _cut(
    monkeypatch: pytest.MonkeyPatch,
    target: object,
    name: str,
    *,
    when: Callable[..., bool] = lambda *a, **k: True,
    after: bool = False,
    error: type[BaseException] = shutdown.Interrupted,
) -> list[bool]:
    """`target.name` 을 처음 부를 때 한 번 끊는다. `after` — 일을 마친 뒤에."""
    real = getattr(target, name)
    fired: list[bool] = []

    def once(*args: Any, **kwargs: Any) -> Any:
        if fired or not when(*args, **kwargs):
            return real(*args, **kwargs)
        fired.append(True)
        if after:
            real(*args, **kwargs)
        raise error

    monkeypatch.setattr(target, name, once)
    return fired


def _work(fake: FakeProvider, rounds: int = 4) -> None:
    """워커를 몇 바퀴 — 끊기면 다음 바퀴가 새 worker 다."""
    with llm_provider.override({"fake": fake}):
        for _ in range(rounds):
            try:
                worker.run_once("test")
            except shutdown.Interrupted:
                shutdown.reset()


def _limit(who: Seat) -> None:
    with with_tenant(who.tenant):
        request = RequestFactory().get(who.url())
        request.user = who.user
        found = session_principal(request)
        assert found is not None
        set_limit(with_scopes(found), MONTHLY_COST_RULE, limit=100, reason="시험: 작은 한도")


def _entries(who: Seat, action: str) -> list[dict[str, Any]]:
    with with_tenant(who.tenant):
        return [e.data for e in LedgerEntry.objects.filter(action=action)]


@pytest.mark.parametrize(
    ("where", "error"),
    [
        ("candidate", shutdown.Interrupted),
        ("alert", shutdown.Interrupted),
        ("alert", RuntimeError),
    ],
)
def test_cut_keeps_ledger_and_candidate_together(
    desk: tuple[Seat, Seat],
    monkeypatch: pytest.MonkeyPatch,
    where: str,
    error: type[BaseException],
) -> None:
    a, _ = desk
    assert _post(_mail(a)) == 200
    fake = FakeProvider().script(
        LlmResponse(
            text=json.dumps(ANSWER), usage=Usage(input=40, output=10), model="m", json=ANSWER
        )
    )
    if where == "candidate":
        fired = _cut(
            monkeypatch,
            Message,
            "save",
            when=lambda *a, **k: k.get("update_fields") == ["ai"],
        )
    else:
        fired = _cut(monkeypatch, intake_ai, "usage_recorded", error=error)
    _work(fake, rounds=1)
    assert fired
    [m] = _cases(a)
    assert bool(_entries(a, LedgerEntry.Action.AI_SUGGESTED)) == bool(m.ai)
    if where == "alert":
        assert m.ai == ANSWER  # 알림은 저장 뒤
    _work(fake)
    [m] = _cases(a)
    assert m.ai == ANSWER
    assert len(_entries(a, LedgerEntry.Action.AI_SUGGESTED)) == 1
    assert len(fake.requests) == 1  # 다시 묻지(과금하지) 않는다


def _limited_suggest(a: Seat) -> None:
    assert _post(_mail(a)) == 200


def _limited_reading(a: Seat) -> None:
    _load(a)
    _paste(a, FakeProvider(), SUN)


PATHS = {"suggest": _limited_suggest, "reading": _limited_reading}


@pytest.mark.parametrize("path", PATHS)
@pytest.mark.parametrize("when", ["before", "during"])
def test_cut_limit_mail_goes_exactly_once(
    desk: tuple[Seat, Seat], monkeypatch: pytest.MonkeyPatch, path: str, when: str
) -> None:
    a, _ = desk
    _limit(a)
    PATHS[path](a)
    mail.outbox.clear()
    if when == "before":  # 한도를 적었고 아직 보내기 전
        fired = _cut(monkeypatch, intake_ai, "admin_emails")
    else:  # 메일 서버가 받은 뒤, 끝을 적기 전
        fired = _cut(monkeypatch, EmailBackend, "send_messages", after=True)
    _work(FakeProvider())
    assert fired
    assert len(mail.outbox) == 1
    assert [e["mailed"] for e in _entries(a, LedgerEntry.Action.AI_LIMITED)] == [True]


def test_failed_limit_mail_is_marked_and_sent_at_the_next_limit(
    desk: tuple[Seat, Seat], monkeypatch: pytest.MonkeyPatch
) -> None:
    a, _ = desk
    _limit(a)
    _limited_suggest(a)
    mail.outbox.clear()
    fired = _cut(monkeypatch, EmailBackend, "send_messages", error=OSError)
    _work(FakeProvider())
    assert fired and mail.outbox == []
    [first] = _entries(a, LedgerEntry.Action.AI_LIMITED)
    assert (first["mailed"], first["mail_failed"]) == (False, True)
    assert _post(_mail(a, message_id="<next@example.com>")) == 200
    _work(FakeProvider())
    assert len(mail.outbox) == 1
