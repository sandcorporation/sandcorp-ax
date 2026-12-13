"""AI 후보: 파서가 비운 칸만, 설정이 막은 칸은 묻지 않음, 테넌트별 월 한도, 비용 원장."""

import json
from pathlib import Path
from typing import Any

import pytest
from django.core import mail
from django.test import RequestFactory, override_settings
from sandcorp_kit.ai.llm import JSON, LlmResponse, ProviderError, Usage
from sandcorp_kit.ai.providers import FakeProvider
from sandcorp_kit.ai.slots import llm_provider
from sandcorp_kit.ai.usage import MONTHLY_COST_RULE
from sandcorp_kit.core import worker
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import Rejected
from sandcorp_kit.core.models import Outbox
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.core.tenancy import session_principal
from sandcorp_kit.perm.effective import with_scopes
from sandcorp_kit.usage.limits import set_limit

from accounts.testing import BROKEN_MAIL, Seat, assert_closed, assert_isolated
from intake import ai as intake_ai
from intake.models import FlowSettings, LedgerEntry, Message, Paste
from orders import ai, parser, reference

pytestmark = pytest.mark.usefixtures("old_drafts")

DATA = Path(__file__).parent / "data" / "reference.json"
# 1건: 거래처·수량이 빔. 2건: 품목이 빔. 3건: 다 채워짐.
BATCH = (
    "--------------- 2026년 4월 14일 화요일 ---------------\n"
    "[모르는이] [오전 9:00] 상토 좀 보내줘\n"
    "[선우길] [오전 9:10] 그 약 두개\n"
    "[반영순] [오전 9:20] 진딧물약 세병"
)


def _answer(data: dict[str, JSON]) -> LlmResponse:
    return LlmResponse(
        text=json.dumps(data), usage=Usage(input=40, output=10), model="m", json=data
    )


def _load(seat: Seat) -> None:
    with with_tenant(seat.tenant):
        reference.replace(json.loads(DATA.read_text()))


def _messages(seat: Seat) -> list[Message]:
    with with_tenant(seat.tenant):
        return list(Message.objects.order_by("paste__pasted_at", "position"))


def _ledger(seat: Seat, action: str) -> list[LedgerEntry]:
    with with_tenant(seat.tenant):
        return list(LedgerEntry.objects.filter(action=action))


def _post(seat: Seat, fake: FakeProvider) -> None:
    """붙여넣기 요청만 — AI 는 워커 일감으로 남는다."""
    with llm_provider.override({"fake": fake}):
        assert seat.client.post(seat.url(), {"text": BATCH}).status_code == 303


def _work(fake: FakeProvider) -> None:
    with llm_provider.override({"fake": fake}):
        worker.run_once("test")


def _paste(seat: Seat, fake: FakeProvider) -> None:
    _post(seat, fake)
    _work(fake)


def test_blanks_skip_filled_and_forbidden_fields() -> None:
    ref = parser.reference_from_dict(json.loads(DATA.read_text()))
    draft = parser.parse(ref, "[모르는이] [오전 9:00] 상토 좀 보내줘", today="2026-04-14")
    assert ai.blanks(draft, []) == ["customer", "qty:0"]
    assert ai.blanks(draft, ["customer"]) == ["qty:0"]
    # 물은 칸이 아니거나 기준 자료에 없는 코드는 버린다.
    answer = {"customer": "C001", "lines": [{"line": 0, "code": "F01", "qty": 3}]}
    assert ai.candidates(ref, ["qty:0"], answer) == {"lines": {"0": {"qty": 3}}}
    assert ai.candidates(ref, ["customer"], {"customer": "X99", "lines": []}) == {}


def _big(n: int) -> dict[str, Any]:
    """기본 자료에 거래처·품목을 n개씩 더한 큰 장부."""
    data: dict[str, Any] = json.loads(DATA.read_text())
    data["customers"] += [
        {**data["customers"][i % 16], "code": f"X{i:04}", "phone": f"010-0001-{i:04}"}
        for i in range(n)
    ]
    data["products"] += [
        {**data["products"][i % 15], "code": f"Y{i:04}", "aliases": []} for i in range(n)
    ]
    return data


def test_shortlist_is_capped_whatever_the_ledger_size() -> None:
    ref = parser.reference_from_dict(_big(2000))
    draft = parser.parse(ref, "[모르는이] [오전 9:00] 그 약 두개", today="2026-04-14")
    wanted = ai.blanks(draft, [])
    assert wanted == ["customer", "item:0"]
    short = ai.shortlist(ref, draft, wanted)
    assert len(short.customers) <= ai.CUSTOMER_LIMIT
    assert 0 < len(short.products[0]) <= ai.PRODUCT_LIMIT
    # 약 별칭이 있는 품목이 앞에 온다.
    assert set(short.products[0]) & {"P01", "P02", "P04"}
    body = ai._variables(ref, draft, wanted, short)["lists"]
    assert body.count("\n") <= ai.CUSTOMER_LIMIT + ai.PRODUCT_LIMIT + 6


def test_no_candidates_no_question() -> None:
    ref = parser.reference_from_dict(json.loads(DATA.read_text()))
    draft = parser.parse(ref, "[ㅁㅁ] [오전 9:00] ㅋㅋ 3개", today="2026-04-14")
    wanted = [w for w in ai.blanks(draft, []) if w != "qty:0"]
    short = ai.shortlist(ref, draft, wanted)
    assert ai._answerable(wanted, short) == []


def test_request_body_is_capped_with_a_big_ledger(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    with with_tenant(a.tenant):
        reference.replace(_big(300))
    fake = FakeProvider().script(*(_answer({"lines": []}) for _ in range(3)))
    _paste(a, fake)
    assert fake.requests  # 같은 이름이 많아 파서가 비운 칸이 늘어도
    for request in fake.requests:
        body = request.messages[-1].content
        codes = [w for w in body.split() if w[:1] in "XYCFPSM" and w[1:].isdigit()]
        assert len(codes) <= ai.CUSTOMER_LIMIT + ai.PRODUCT_LIMIT
    assert _messages(a)[0].draft["customer"]["code"] is None  # 확인 필요로 남는다


def test_candidates_only_for_blanks_and_cost_in_ledger(two_tenants: tuple[Seat, Seat]) -> None:
    a, b = two_tenants
    _load(a)
    _load(b)
    fake = FakeProvider().script(
        _answer({"customer": "C001", "lines": [{"line": 0, "code": "F01", "qty": 5}]}),
        _answer({"customer": "C002", "lines": [{"line": 0, "code": "P01", "qty": 9}]}),
    )
    _paste(a, fake)
    assert len(fake.requests) == 2  # 다 채워진 3건은 묻지 않는다
    # 물을 칸에 필요한 후보만: 1건(거래처·수량)은 거래처 후보만, 2건(품목)은 품목 후보만.
    asked_customer, asked_item = (r.messages[-1].content for r in fake.requests)
    assert "거래처 후보" in asked_customer and "품목 후보" not in asked_customer
    assert "품목 후보" in asked_item and "거래처 후보" not in asked_item
    first, second, third = _messages(a)
    assert first.ai == {"customer": ["C001"], "lines": {"0": {"qty": 5}}}
    product = second.draft["lines"][0]
    assert product["code"] is None
    assert set(second.ai) == {"lines"}  # 파서가 채운 거래처·수량에는 후보가 없다
    assert set(second.ai["lines"]["0"]) <= {"code"}
    assert third.ai == {}
    # 칸은 채우지 않는다.
    assert first.draft["customer"]["code"] is None
    page = a.client.get(a.url()).content.decode()
    assert 'label="AI 후보"' in page
    suggested = _ledger(a, LedgerEntry.Action.AI_SUGGESTED)
    assert len(suggested) == 2
    assert all(float(e.data["cost_usd"]) > 0 for e in suggested)
    assert _ledger(b, LedgerEntry.Action.AI_SUGGESTED) == []
    assert_isolated(b, ["", "api/messages"], ["모르는이", "AI 후보"])


def test_settings_turn_off_fields_and_ai(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    _load(a)
    with with_tenant(a.tenant):
        FlowSettings.objects.create(flow="orders", ai_skip=["customer", "item"])
    fake = FakeProvider().script(_answer({"customer": "C001", "lines": [{"line": 0, "qty": 4}]}))
    _paste(a, fake)
    assert len(fake.requests) == 1  # 수량이 빈 1건만
    assert _messages(a)[0].ai == {"lines": {"0": {"qty": 4}}}
    body = fake.requests[0].messages[-1].content
    assert "수량" in body
    # 막은 칸은 묻지도 싣지도 않는다: 거래처·품목 목록이 본문에 없다.
    assert "거래처" not in body and "C001" not in body
    assert "품목" not in body and "F01" not in body
    with with_tenant(a.tenant):
        FlowSettings.objects.update(ai_enabled=False)
    fake = FakeProvider()
    _paste(a, fake)
    assert fake.requests == []


def _principal(seat: Seat) -> Principal:
    request = RequestFactory().get(seat.url())
    request.user = seat.user
    found = session_principal(request)
    assert found is not None
    return with_scopes(found)


def test_monthly_limit_per_tenant(two_tenants: tuple[Seat, Seat]) -> None:
    a, b = two_tenants
    _load(a)
    _load(b)
    with with_tenant(a.tenant):
        set_limit(_principal(a), MONTHLY_COST_RULE, limit=100, reason="시험: 작은 한도")
    fake = FakeProvider()
    _paste(a, fake)
    assert fake.requests == []  # 한도에 걸려 부르지 않는다
    assert all(m.ai == {} for m in _messages(a))
    assert len(_messages(a)) == 3  # 파서 초안은 그대로
    limited = _ledger(a, LedgerEntry.Action.AI_LIMITED)
    assert len(limited) == 1
    assert len(mail.outbox) == 1
    assert mail.outbox[0].to == [a.user.email]
    _paste(a, FakeProvider())
    assert len(_ledger(a, LedgerEntry.Action.AI_LIMITED)) == 2
    assert len(mail.outbox) == 1  # 그달 메일은 한 번
    # 다른 테넌트는 영향 없음.
    fake = FakeProvider().script(_answer({"customer": "C001", "lines": []}), _answer({"lines": []}))
    _paste(b, fake)
    assert len(fake.requests) == 2
    assert _messages(b)[0].ai == {"customer": ["C001"]}
    assert _ledger(b, LedgerEntry.Action.AI_LIMITED) == []


def test_limit_mail_failure_does_not_fail_the_paste(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    _load(a)
    with with_tenant(a.tenant):
        set_limit(_principal(a), MONTHLY_COST_RULE, limit=100, reason="시험: 작은 한도")
    with override_settings(EMAIL_BACKEND=BROKEN_MAIL):
        _paste(a, FakeProvider())  # 303 이어야 한다
    assert len(_messages(a)) == 3
    (limited,) = _ledger(a, LedgerEntry.Action.AI_LIMITED)
    assert (limited.data["mailed"], limited.data["mail_failed"]) == (False, True)
    _paste(a, FakeProvider())  # 다음에 한도에 걸릴 때 다시 보낸다
    assert len(mail.outbox) == 1


def test_paste_answers_before_ai_and_worker_fills(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    _load(a)
    fake = FakeProvider().script(
        _answer({"customer": "C001", "lines": [{"line": 0, "qty": 5}]}),
        _answer({"lines": [{"line": 0, "code": "P01"}]}),
    )
    _post(a, fake)
    assert fake.requests == []  # 응답은 AI 가 얼마나 느리든 부르기 전에 온다
    page = a.client.get(a.url()).content.decode()
    assert "AI 후보 찾는 중" in page and 'role="status"' in page
    assert a.client.get(a.url("api/ai")).json() == {"working": 1, "reading": {}}
    _work(fake)
    assert len(fake.requests) == 2
    assert _messages(a)[0].ai == {"customer": ["C001"], "lines": {"0": {"qty": 5}}}
    assert a.client.get(a.url("api/ai")).json() == {"working": 0, "reading": {}}
    page = a.client.get(a.url()).content.decode()
    assert "AI 후보 찾는 중" not in page and 'label="AI 후보"' in page


def test_same_job_twice_does_not_repeat_candidates(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    _load(a)
    fake = FakeProvider().script(_answer({"customer": "C001", "lines": []}), _answer({"lines": []}))
    _post(a, fake)
    with with_tenant(a.tenant):
        row = Outbox.objects.get(topic=intake_ai.TOPIC)
        assert intake_ai.queue(Paste.objects.get(), _principal(a)) == row  # 묶음 하나에 일감 하나
    _work(fake)
    again = FakeProvider()
    with with_tenant(a.tenant), llm_provider.override({"fake": again}):
        intake_ai.SuggestHandler().send(row)  # 임대가 끝나 다시 집힌 일감
    assert again.requests == []
    assert len(_ledger(a, LedgerEntry.Action.AI_SUGGESTED)) == 2
    assert _messages(a)[0].ai == {"customer": ["C001"]}


def test_crash_after_the_call_does_not_ask_again(
    two_tenants: tuple[Seat, Seat], monkeypatch: pytest.MonkeyPatch
) -> None:
    """AI 가 답한 뒤 원장에 쓰기 전에 죽어도, 일감이 다시 돌 때 같은 건을 다시 묻지 않는다."""
    a, _ = two_tenants
    _load(a)
    fake = FakeProvider().script(_answer({"customer": "C001", "lines": []}), _answer({"lines": []}))
    _post(a, fake)
    with with_tenant(a.tenant):
        row = Outbox.objects.get(topic=intake_ai.TOPIC)
        create = LedgerEntry.objects.create
        monkeypatch.setattr(LedgerEntry.objects, "create", lambda **_: 1 / 0)
        with llm_provider.override({"fake": fake}), pytest.raises(ZeroDivisionError):
            intake_ai.SuggestHandler().send(row)
        monkeypatch.setattr(LedgerEntry.objects, "create", create)
        asked = len(fake.requests)
        with llm_provider.override({"fake": fake}):
            intake_ai.SuggestHandler().send(row)
    assert asked == 1
    assert len(fake.requests) == 2  # 첫 건은 다시 묻지 않고, 둘째 건만 새로 묻는다
    assert len(_ledger(a, LedgerEntry.Action.AI_SUGGESTED)) == 2


def test_failed_or_limited_ai_leaves_reason(two_tenants: tuple[Seat, Seat]) -> None:
    a, b = two_tenants
    _load(a)
    _load(b)
    # 모델 오류: 그 건은 확인 전, 이유가 보인다.
    fake = FakeProvider().script(
        ProviderError("down", answered=True, status=500), _answer({"lines": []})
    )
    _paste(a, fake)
    first = _messages(a)[0]
    assert first.state == Message.State.PENDING and first.ai == {}
    page = a.client.get(a.url(f"?m={first.pk}")).content.decode()
    assert intake_ai.NO_ANSWER in page and "AI 후보 없음" in page
    # 한도: 물을 건 둘 다 이유가 보인다.
    with with_tenant(b.tenant):
        set_limit(_principal(b), MONTHLY_COST_RULE, limit=100, reason="시험: 작은 한도")
    _paste(b, FakeProvider())
    for m in _messages(b)[:2]:
        page = b.client.get(b.url(f"?m={m.pk}")).content.decode()
        assert intake_ai.LIMITED in page and m.state == Message.State.PENDING
    assert intake_ai.LIMITED not in b.client.get(b.url(f"?m={_messages(b)[2].pk}")).content.decode()


def test_job_that_gives_up_shows_reason(
    two_tenants: tuple[Seat, Seat], monkeypatch: pytest.MonkeyPatch
) -> None:
    a, _ = two_tenants
    _load(a)

    def broken(*_: object) -> int:
        raise Rejected("기준 자료를 읽지 못함")

    monkeypatch.setattr(intake_ai, "suggest", broken)
    _paste(a, FakeProvider())
    first = _messages(a)[0]
    page = a.client.get(a.url(f"?m={first.pk}")).content.decode()
    assert intake_ai.JOB_FAILED in page and first.state == Message.State.PENDING
    assert a.client.get(a.url("api/ai")).json() == {"working": 0, "reading": {}}


def test_other_tenant_cannot_poll_ai(two_tenants: tuple[Seat, Seat]) -> None:
    a, b = two_tenants
    _load(a)
    _post(a, FakeProvider())
    assert a.client.get(a.url("api/ai")).json() == {"working": 1, "reading": {}}
    assert_closed(b, a, ["api/ai"])
    assert b.client.get(b.url("api/ai")).json() == {
        "working": 0,
        "reading": {},
    }  # A 의 묶음은 B 에 안 셈
