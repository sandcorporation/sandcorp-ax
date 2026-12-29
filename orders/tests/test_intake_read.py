"""접수한 주문 글의 읽기 일감: 건 읽기 → 품목 읽기(#443). 제공자는 가짜다."""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast

import pytest
from sandcorp_kit.ai.llm import LlmRequest, LlmResponse, ProviderError, Usage
from sandcorp_kit.ai.models import AiRun
from sandcorp_kit.ai.providers import FakeProvider
from sandcorp_kit.ai.slots import llm_provider
from sandcorp_kit.ai.usage import MONTHLY_COST_RULE
from sandcorp_kit.core import worker
from sandcorp_kit.core.clock import FixedClock, now, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.usage.limits import set_limit

from accounts.testing import Seat
from intake import retention, services
from intake.models import FlowSettings, LedgerEntry, MailHead, Message, Paste
from orders import intake_read, reading
from orders.tests.test_card_draft import form, lines_of
from orders.tests.test_confirm_box import _load, _messages
from orders.tests.test_reading import _principal
from proposals.models import CustomerProposal
from slack import cards as slack_cards

TEXT = "천기봉입니다\n복합 열포, 비료 두포 내일\n석회도 볼게요"
# 천기봉은 같은 이름·전화가 둘이라, 거래처가 하나로 정해져야 하는 시험은 선우길을 쓴다.
SUN = "선우길입니다\n복합 열포, 비료 두포 내일"
TWO = "[선우길] [오전 9:00] 복합 열포 010-0000-1007\n[박말순] [오전 9:10] 석회 두포\n수고하세요"


def _answer(data: dict[str, Any]) -> LlmResponse:
    text = json.dumps(data, ensure_ascii=False)
    return LlmResponse(text=text, usage=Usage(input=40, output=10), model="m", json=data)


def _quote(line: int, quote: str, **more: Any) -> dict[str, Any]:
    return {"line": line, "quote": quote, **more}


def _case(first: int, last: int, **more: Any) -> dict[str, Any]:
    return {"first": first, "last": last, "kind": "order", **more}


def _line(line: int, said: str, code: str, qty: str, value: int) -> dict[str, Any]:
    return {
        "said": _quote(line, said),
        "code": code,
        "matches": [code],
        "qty": _quote(line, qty, value=value),
    }


def _one_case() -> LlmResponse:
    return _answer({"cases": [_case(1, 3, customer=_quote(1, "천기봉", code="C004"))]})


def _sun_case() -> LlmResponse:
    return _answer({"cases": [_case(1, 2, customer=_quote(1, "선우길", code="C007"))]})


def _two_lines() -> LlmResponse:
    lines = [_line(2, "복합", "F01", "열포", 10), _line(2, "비료", "F02", "두포", 2)]
    return _answer({"lines": lines})


def _post(seat: Seat, fake: FakeProvider, text: str = TEXT) -> Message:
    old = {m.pk for m in _messages(seat)}
    with llm_provider.override({"fake": fake}):
        assert seat.client.post(seat.url(), {"text": text}).status_code == 303
    [blank] = [m for m in _messages(seat) if m.pk not in old]
    return blank


def _work(fake: FakeProvider) -> None:
    with llm_provider.override({"fake": fake}):
        worker.run_once("test")


def _page(seat: Seat, m: Message) -> str:
    return seat.client.get(seat.url(f"?m={m.pk}")).content.decode()


def _fresh(seat: Seat, m: Message) -> Message:
    with with_tenant(seat.tenant):
        return Message.objects.get(pk=m.pk)


def _waiting(seat: Seat) -> set[str]:
    with with_tenant(seat.tenant):
        return set(slack_cards._waiting().values_list("pk", flat=True))


def test_paste_returns_first_and_the_card_fills_in_two_steps(
    two_tenants: tuple[Seat, Seat],
) -> None:
    a, _ = two_tenants
    _load(a)
    fake = FakeProvider().script(_one_case(), _two_lines())
    m = _post(a, fake)
    assert fake.requests == []  # 요청은 AI 를 기다리지 않는다
    page = _page(a, m)
    assert "읽는 중" in page and "손으로 채우기" in page and "data-read-poll" in page
    assert _waiting(a) == set()  # Slack 카드는 읽기가 끝난 뒤
    a.client.post(a.url(f"m/{m.pk}/"), {"action": "skip"})  # 읽는 중인 카드는 잠겨 있다
    assert _fresh(a, m).state == Message.State.PENDING

    _work(fake)
    assert _fresh(a, m).reading == Message.Reading.ITEMS
    assert "품목 읽는 중" in _page(a, m)
    working = a.client.get(a.url("api/ai?flow=orders")).json()
    assert working["reading"] == {m.pk: "items"}

    _work(fake)
    assert _fresh(a, m).reading == Message.Reading.DONE
    assert _waiting(a) == {m.pk}
    page = _page(a, m)
    # 두 줄 모두 수량의 원문이 카드와 본문 표시에 나온다.
    for quote in ("열포", "두포"):
        assert f"원문 「{quote}」" in page
        assert f'<mark class="hl">{quote}</mark>' in page


def test_a_mail_from_a_known_sender_is_read_once(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    _load(a)
    once = _case(1, 1, customer=_quote(1, "선우길", code="C007"))
    once["lines"] = [_line(1, "석회", "F04", "두포", 2)]
    fake = FakeProvider().script(_sun_case(), _two_lines(), _answer({"cases": [once]}))

    def mail(m: Message) -> None:
        """붙여넣은 묶음을 메일로 받은 것으로 — 머리줄의 보낸 사람이 있다."""
        with with_tenant(a.tenant):
            MailHead.objects.create(
                paste_id=m.paste_id,
                dedupe=m.pk,
                sender="buyer@example.com",
                sender_name="선우길",
                sender_hash="h1",
                received_at=now(),
            )

    first = _post(a, fake, SUN)
    mail(first)
    _work(fake)
    _work(fake)
    url = a.url(f"m/{first.pk}/")
    day = {"delivery_date": "2026-12-15"}  # 「내일」을 AI 가 배송일로 안 내면 직원이 넣는다
    assert a.client.post(url, form(_fresh(a, first), a, **day)).status_code == 303
    second = _post(a, fake, "선우길 석회 두포")
    mail(second)
    _work(fake)  # 같은 보낸 사람의 확인한 건이 한 곳 — 한 번에 읽는다
    second = _fresh(a, second)
    assert (second.reading, len(fake.requests)) == (Message.Reading.DONE, 3)
    assert [x["code"] for x in second.draft["lines"]] == ["F04"]


def test_batch_is_split_and_an_unmatched_case_is_read_again(
    two_tenants: tuple[Seat, Seat],
) -> None:
    a, _ = two_tenants
    _load(a)
    first = _line(1, "복합", "F01", "열포", 10)
    wrong = _line(2, "석회", "F01", "두포", 9)  # 다른 거래처의 맥락으로 읽은 품목 — 버린다
    once = [
        _case(1, 1, customer=_quote(1, "선우길", code="C007"), lines=[first]),
        _case(2, 2, customer=_quote(2, "박말순", code="C001"), lines=[wrong]),
    ]
    again = _answer({"lines": [_line(2, "석회", "F04", "두포", 2)]})
    fake = FakeProvider().script(_answer({"cases": once}), again)
    with use_clock(FixedClock(datetime(2026, 12, 13, 15, 30, tzinfo=UTC))):
        m = _post(a, fake, TWO)  # 글의 전화번호로 거래처가 정해져 한 번에 읽는다
    _work(fake)
    assert "접수한 날: 2026-12-14" in fake.requests[0].messages[-1].content  # 서울 날짜
    one, two = _messages(a)
    assert (one.reading, two.reading) == (Message.Reading.DONE, Message.Reading.ITEMS)
    assert two.draft["lines"] == []
    _work(fake)
    one, two = _messages(a)
    assert [x["code"] for x in one.draft["lines"]] == ["F01"]
    assert [(x["code"], x["qty"]) for x in two.draft["lines"]] == [("F04", 2)]
    assert len(fake.requests) == 2
    page = _page(a, m)
    assert page.index("어느 건에도 들지 않은 줄") < page.index('class="ax-row')
    assert "수고하세요" in page


def test_a_rerun_job_neither_duplicates_cases_nor_bills_twice(
    two_tenants: tuple[Seat, Seat], monkeypatch: pytest.MonkeyPatch
) -> None:
    a, _ = two_tenants
    _load(a)
    cases = [
        _case(1, 1, customer=_quote(1, "천기봉", code="C004")),
        _case(2, 2, customer=_quote(2, "선우길", code="C007")),
    ]
    items = [_answer({"lines": [_line(n, "석회", "F04", "두포", 2)]}) for n in (1, 2)]
    fake = FakeProvider().script(_answer({"cases": cases}), *items)
    _post(a, fake, "[천기봉] [오전 9:00] 석회 두포\n[선우길] [오전 9:10] 석회 두포")

    apply = intake_read._set_draft
    broken = {"on": True}

    def once_broken(*args: Any) -> None:
        if broken.pop("on", False):
            raise RuntimeError("시험: 반영 중 끊김")
        apply(*args)

    monkeypatch.setattr(intake_read, "_set_draft", once_broken)
    _work(fake)  # 답은 받았고 반영에서 끊긴다
    assert [m.reading for m in _messages(a)] == [Message.Reading.CASE]
    with use_clock(FixedClock(now() + timedelta(minutes=2))):
        _work(fake)  # 건 읽기를 다시 — 부르지 않고 앞 답을 쓴다
        assert len(fake.requests) == 1
        broken["on"] = True
        _work(fake)  # 품목 두 건 가운데 하나가 끊긴다
    with use_clock(FixedClock(now() + timedelta(minutes=10))):
        _work(fake)
    assert [m.reading for m in _messages(a)] == [Message.Reading.DONE] * 2
    assert len(fake.requests) == 3
    with with_tenant(a.tenant):
        billed = LedgerEntry.objects.filter(action=LedgerEntry.Action.AI_SUGGESTED)
        assert billed.count() == AiRun.objects.count() == 3


def test_a_late_answer_is_dropped_after_filling_by_hand(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    _load(a)

    def by_hand_while_reading(answer: LlmResponse) -> Any:
        def step(_: LlmRequest) -> LlmResponse:
            [busy] = [m for m in _messages(a) if m.reading in Message.BUSY]
            services.by_hand(busy.pk, a.user)
            return answer

        return step

    # 건 읽기 중
    fake = FakeProvider().script(by_hand_while_reading(_one_case()))
    m = _post(a, fake)
    _work(fake)
    m = _fresh(a, m)
    assert (m.reading, m.draft["lines"], m.draft["customer"]["code"]) == ("manual", [], None)
    assert len(_messages(a)) == 1 and len(fake.requests) == 1

    # 품목 읽기 중 — 거래처는 남고 늦게 온 품목은 버린다. 버튼으로 누른다.
    fake = FakeProvider().script(_sun_case(), _two_lines())
    n = _post(a, fake, SUN)
    _work(fake)
    assert a.client.post(a.url(f"m/{n.pk}/"), {"action": "by_hand"}).status_code == 303
    _work(fake)
    n = _fresh(a, n)
    assert (n.reading, n.draft["lines"], n.draft["customer"]["code"]) == ("manual", [], "C007")
    assert n.pk in _waiting(a) and "손으로 채우기" not in _page(a, n)


@pytest.mark.parametrize(
    ("settings", "limit", "steps", "state", "why", "customer"),
    [
        pytest.param({"ai_enabled": False}, 0, [], "failed", intake_read.OFF, None, id="꺼짐"),
        pytest.param({}, 0, ["boom"], "failed", reading.NO_ANSWER, None, id="건 읽기 실패"),
        pytest.param({}, 100, [], "failed", reading.LIMITED, None, id="한도"),
        pytest.param(
            {}, 0, ["case", "boom"], "read", intake_read.NO_ITEMS, "C007", id="품목 읽기 실패"
        ),
        pytest.param(
            {"ai_skip": ["item", "qty"]},
            0,
            ["case"],
            "read",
            "품목·수량",
            "C007",
            id="하지 않는 일",
        ),
    ],
)
def test_a_failure_says_why_and_can_be_confirmed_by_hand(
    two_tenants: tuple[Seat, Seat],
    settings: dict[str, Any],
    limit: int,
    steps: list[str],
    state: str,
    why: str,
    customer: str | None,
) -> None:
    a, _ = two_tenants
    _load(a)
    with with_tenant(a.tenant):
        FlowSettings.objects.create(flow="orders", **settings)
        if limit:
            set_limit(_principal(a), MONTHLY_COST_RULE, limit=limit, reason="시험: 작은 한도")
    answers: dict[str, LlmResponse | ProviderError] = {
        "case": _sun_case(),
        "boom": ProviderError("시험: 끊김", answered=False),
    }
    fake = FakeProvider().script(*(answers[s] for s in steps))
    m = _post(a, fake, SUN)
    _work(fake)
    _work(fake)
    m = _fresh(a, m)
    assert (m.reading, m.draft["customer"]["code"]) == (state, customer)
    assert why in m.reading_why and why in _page(a, m)
    assert not fake.steps and m.pk in _waiting(a)
    assert m.text == SUN and "복합 열포, 비료 두포 내일" in _page(a, m)  # 글은 남는다
    url = a.url(f"m/{m.pk}/")
    added = {"customer": "C004", "action": "add_line"}
    assert a.client.post(url, form(m, a, **added)).status_code == 303
    if steps == ["case", "boom"]:  # 거래처를 바꾸면 그 거래처로 품목을 다시 읽는다. 또 끊긴다
        assert _fresh(a, m).reading == "items"
        fake.script(answers["boom"])
        _work(fake)
    values = {"code-0": "F01", "qty-0": "3", "unit-0": "포", "delivery_date": "2026-12-20"}
    assert a.client.post(url, form(m, a, **values)).status_code == 303
    [line] = lines_of(a)
    assert (line.code, line.customer_code) == ("F01", "C004")


def test_the_limit_reached_between_the_two_calls_keeps_the_case_and_says_why(
    two_tenants: tuple[Seat, Seat],
) -> None:
    a, _ = two_tenants
    _load(a)
    fake = FakeProvider().script(_sun_case())
    m = _post(a, fake, SUN)
    _work(fake)  # 건 읽기
    with with_tenant(a.tenant):
        set_limit(_principal(a), MONTHLY_COST_RULE, limit=1, reason="시험: 쓴 만큼에서 닫음")
    _work(fake)  # 품목 읽기 — 부르지 않는다
    m = _fresh(a, m)
    assert len(fake.requests) == 1
    assert (m.reading, m.draft["customer"]["code"], m.draft["lines"]) == ("read", "C007", [])
    assert m.reading_why == f"{intake_read.NO_ITEMS} {reading.LIMITED}"
    page = _page(a, m)
    assert m.reading_why in page and "복합 열포, 비료 두포 내일" in page
    added = {"customer": "C007", "action": "add_line"}
    assert a.client.post(a.url(f"m/{m.pk}/"), form(m, a, **added)).status_code == 303
    values = {"code-0": "F01", "qty-0": "3", "unit-0": "포", "delivery_date": "2026-12-20"}
    assert a.client.post(a.url(f"m/{m.pk}/"), form(m, a, **values)).status_code == 303
    [line] = lines_of(a)
    assert (line.code, line.customer_code) == ("F01", "C007")


def test_new_customer_is_proposed_after_reading_and_old_records_are_emptied(
    two_tenants: tuple[Seat, Seat],
) -> None:
    a, _ = two_tenants
    _load(a)
    party = {"name": _quote(1, "한솔농원")}
    fake = FakeProvider().script(_answer({"cases": [_case(1, 2, party=party)]}), _two_lines())
    m = _post(a, fake, "한솔농원입니다\n복합 열포, 비료 두포 내일")

    def proposals() -> int:
        with with_tenant(a.tenant):
            return CustomerProposal.objects.count()

    _work(fake)
    assert proposals() == 0  # 품목을 읽는 중에는 아직
    _work(fake)
    assert proposals() == 1 and _fresh(a, m).reading == Message.Reading.DONE

    with with_tenant(a.tenant):
        old = now() - retention.KEEP * 2
        Paste.objects.filter(pk=m.paste_id).update(source=Paste.Source.MAIL, pasted_at=old)
        assert AiRun.objects.count() == 2
        retention.purge()
        assert set(AiRun.objects.values_list("input_text", "output")) == {("", None)}


def test_the_staff_who_forwarded_a_mail_is_not_the_customer_clue() -> None:
    paste = cast(Paste, SimpleNamespace(pasted_at=datetime(2026, 12, 14, tzinfo=UTC)))

    def sender(manual: bool) -> str:
        head = SimpleNamespace(sender_name="선우길", sender="s@example.test", manual=manual)
        return intake_read._received(paste, cast(MailHead, head)).sender

    assert (sender(False), sender(True)) == ("선우길", "")


@pytest.fixture
def before_the_noted_day() -> Iterator[None]:
    with use_clock(FixedClock(datetime(2026, 12, 14, 3, 0, tzinfo=UTC))):
        yield


@pytest.mark.usefixtures("before_the_noted_day")
def test_a_date_in_the_note_is_written_beside_the_words_and_printed(
    two_tenants: tuple[Seat, Seat],
) -> None:
    a, _ = two_tenants
    _load(a)
    text = "선우길입니다\n복합 열포 4포\n내일 오전이 좋아요\n20일엔 경비실"
    notes = [
        _quote(3, "내일 오전", date="2026-12-15"),
        _quote(4, "20일엔 경비실", date="2026-12-21"),  # 글의 날과 달라 붙이지 않는다
    ]
    case = _case(1, 4, customer=_quote(1, "선우길", code="C007"), notes=notes)
    items = {"lines": [_line(2, "복합", "F01", "4포", 4)]}
    fake = FakeProvider().script(_answer({"cases": [case]}), _answer(items))
    m = _post(a, fake, text)
    _work(fake)
    _work(fake)
    m = _fresh(a, m)
    assert m.draft["note"] == "내일 오전(12/15) / 20일엔 경비실"
    assert m.draft["delivery_date"] == ""  # 비고에 둔 날짜 말도 배송일을 묻는다
    sent = form(m, a, delivery_date="2026-12-15")
    assert a.client.post(a.url(f"m/{m.pk}/"), sent).status_code == 303
    page = a.client.get(a.url("dispatch/?day=2026-12-15")).content.decode()
    assert "내일 오전(12/15) / 20일엔 경비실" in page
