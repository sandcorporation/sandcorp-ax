"""AI 후보: 파서가 비운 칸만, 설정이 막은 칸은 묻지 않음, 테넌트별 월 한도, 비용 원장."""

import json
from pathlib import Path
from typing import Any

from django.core import mail
from django.test import RequestFactory, override_settings
from sandcorp_kit.ai.llm import JSON, LlmResponse, Usage
from sandcorp_kit.ai.providers import FakeProvider
from sandcorp_kit.ai.slots import llm_provider
from sandcorp_kit.ai.usage import MONTHLY_COST_RULE
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.core.tenancy import session_principal
from sandcorp_kit.perm.effective import with_scopes
from sandcorp_kit.usage.limits import set_limit

from accounts.testing import BROKEN_MAIL, Seat, assert_isolated
from intake.models import FlowSettings, LedgerEntry, Message
from orders import ai, parser, reference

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


def _paste(seat: Seat, fake: FakeProvider) -> None:
    with llm_provider.override({"fake": fake}):
        assert seat.client.post(seat.url(), {"text": BATCH}).status_code == 303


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
        FlowSettings.objects.create(ai_skip=["customer", "item"])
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
