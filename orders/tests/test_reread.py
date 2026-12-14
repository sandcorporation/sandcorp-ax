"""거래처를 골라 그 거래처로 품목을 다시 읽기(#444). 제공자는 가짜다."""

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import pytest
from django.db import transaction
from sandcorp_kit.ai.llm import LlmRequest, LlmResponse, ProviderError
from sandcorp_kit.ai.providers import FakeProvider
from sandcorp_kit.core.context import with_tenant

from accounts.testing import Seat
from intake import flows
from intake.models import Message
from orders import draft as drafting
from orders import intake_read, reread
from orders.models import Word
from orders.tests.test_card_draft import form
from orders.tests.test_confirm_box import _load
from orders.tests.test_intake_read import (
    _answer,
    _case,
    _fresh,
    _line,
    _page,
    _post,
    _quote,
    _work,
)
from orders.tests.test_reading import _principal
from proposals.models import CustomerProposal
from proposals.services import CONFIRM_SCOPE
from slack import customer as slack_customer

TEXT = "선우길입니다\n복합 열포, 웃거름 두포\n늘거름 세포, 탄저약도 내일"


def _word(seat: Seat, word: str, code: str, customer: str, **more: Any) -> str:
    """직원이 가르친 말. `customer` 가 비면 전체가 쓰는 말."""
    with with_tenant(seat.tenant):
        more = {"kind": Word.Kind.ITEM, "source": "staff", **more}
        return str(
            Word.objects.create(
                word=word, key=drafting.key_of(word), code=code, customer=customer, **more
            ).pk
        )


def _items(third: str, *extra: dict[str, Any]) -> LlmResponse:
    lines = [
        _line(2, "복합", "F01", "열포", 10),
        _line(2, "웃거름", "F02", "두포", 2),
        _line(3, "늘거름", third, "세포", 3),
    ]
    return _answer({"lines": [*lines, *extra]})


def _read() -> LlmResponse:
    """선우길(C007) 한 건, 세 줄."""
    return _answer({"cases": [_case(1, 3, customer=_quote(1, "선우길", code="C007"))]})


def _codes(m: Message) -> list[tuple[str | None, Any]]:
    return [(x["code"], x["qty"]) for x in m.draft["lines"]]


def _send(seat: Seat, m: Message, **extra: str) -> None:
    data = form(_fresh(seat, m), seat, **extra)
    assert seat.client.post(seat.url(f"m/{m.pk}/"), data).status_code == 303


def test_picking_a_customer_reads_again_and_keeps_what_staff_changed(
    two_tenants: tuple[Seat, Seat],
) -> None:
    a, _ = two_tenants
    _load(a)
    _word(a, "늘거름", "F04", "C007")
    _word(a, "늘거름", "F03", "C001")
    # 다시 읽은 답의 「탄저약」은 직원이 더한 줄과 코드가 같다.
    other = _items("F03", {"said": _quote(3, "탄저약"), "code": "P01", "matches": ["P01"]})
    fake = FakeProvider().script(_read(), _items("F04"), other)
    m = _post(a, fake, TEXT)
    _work(fake)
    _work(fake)
    assert _codes(_fresh(a, m)) == [("F01", 10), ("F02", 2), ("F04", 3)]
    assert "data-reread" in _page(a, m)

    day = "2026-12-15"  # 「내일」을 AI 가 배송일로 안 냈다 — 직원이 넣은 날도 남는다
    _send(a, m, action="add_line", delivery_date=day, **{"qty-0": "15", "drop-1": "1"})
    _send(a, m, action="reread", customer="C001", **{"code-2": "P01", "qty-2": "5"})
    picked = _fresh(a, m)
    assert (picked.customer_code, picked.reading) == ("C001", Message.Reading.ITEMS)
    # 앞 거래처의 말로 채운 품목은 바로 비운다.
    assert _codes(picked) == [("F01", 15), (None, 3), ("P01", 5)]
    assert "읽는 중" in _page(a, m)

    _work(fake)
    done = _fresh(a, m)
    assert (done.reading, done.reading_why) == (Message.Reading.DONE, "")
    assert _codes(done) == [("F01", 15), ("F03", 3), ("P01", 5)]
    assert done.draft["delivery_date"] == picked.draft["delivery_date"] == day
    assert len(fake.requests) == 3

    for customer, third in (("C007", "F04"), ("C001", "F03")):  # 되돌아가면 끝난 답을 다시 쓴다
        _send(a, m, action="reread", customer=customer)
        _work(fake)
        assert _codes(_fresh(a, m)) == [("F01", 15), (third, 3), ("P01", 5)]
    assert len(fake.requests) == 3


def test_a_late_answer_is_dropped_and_a_failure_keeps_the_lines(
    two_tenants: tuple[Seat, Seat],
) -> None:
    a, _ = two_tenants
    _load(a)

    def picked_again_while_reading(_: LlmRequest) -> LlmResponse:
        with with_tenant(a.tenant), transaction.atomic():
            row = Message.objects.select_for_update().get(pk=m.pk)
            draft = drafting.draft_from_dict(row.draft)
            draft.customer.code = "C004"
            fields = intake_read.queue_again(row, draft, _principal(a))
            row.draft = drafting.draft_to_dict(draft)
            flows.save_draft(row, fields)
        return _items("F03")

    down = ProviderError("시험: 끊김", answered=False)
    fake = FakeProvider().script(_read(), _items("F04"), picked_again_while_reading, down)
    m = _post(a, fake, TEXT)
    _work(fake)
    _work(fake)
    _send(a, m, action="reread", customer="C001")
    left = _codes(_fresh(a, m))

    _work(fake)  # 그 사이 거래처가 또 바뀐 답
    late = _fresh(a, m)
    assert (late.customer_code, late.reading) == ("C004", Message.Reading.ITEMS)
    assert _codes(late) == left

    _work(fake)
    failed = _fresh(a, m)
    assert failed.reading == Message.Reading.DONE and _codes(failed) == left
    assert failed.reading_why.startswith(intake_read.NOT_AGAIN)
    assert intake_read.NOT_AGAIN in _page(a, m)


def test_a_card_filled_by_hand_is_not_read_again(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    _load(a)
    fake = FakeProvider().script(_read())
    m = _post(a, fake, TEXT)
    _work(fake)
    a.client.post(a.url(f"m/{m.pk}/"), {"action": "by_hand"})  # 품목 읽는 중에 손으로
    _send(a, m, action="reread", customer="C001")
    _work(fake)
    m = _fresh(a, m)
    assert (m.customer_code, m.reading) == ("C001", Message.Reading.MANUAL)
    assert len(fake.requests) == 1 and "data-reread" not in _page(a, m)


@pytest.mark.parametrize("way", ["panel", "slack"])
def test_matching_a_new_customer_reads_again(two_tenants: tuple[Seat, Seat], way: str) -> None:
    a, _ = two_tenants
    _load(a)
    _word(a, "늘거름", "F04", "C007")
    unknown = _answer({"cases": [_case(1, 3, party={"name": _quote(1, "한솔농원")})]})
    fake = FakeProvider().script(unknown, _items("F03"), _items("F04"))
    m = _post(a, fake, TEXT.replace("선우길", "한솔농원"))
    _work(fake)
    _work(fake)
    with with_tenant(a.tenant):
        proposal = CustomerProposal.objects.get()
        proposal.candidates = [{"code": "C007"}]
        proposal.save(update_fields=["candidates"])

    if way == "panel":  # 화면에서 고친 수량도 함께 온다
        data = form(_fresh(a, m), a, step="other", other="C007", **{"qty-0": "15"})
        assert a.client.post(a.url(f"m/{m.pk}/customer/"), data).status_code == 303
    else:
        who = _principal(a)
        press = SimpleNamespace(
            action="same",
            principal=replace(who, scopes=who.scopes | {CONFIRM_SCOPE}),
            membership=SimpleNamespace(user=a.user),
        )
        with with_tenant(a.tenant):
            slack_customer.press(press, _fresh(a, m))  # type: ignore[arg-type]
    assert _fresh(a, m).reading == Message.Reading.ITEMS

    _work(fake)
    done = _fresh(a, m)
    assert (done.customer_code, done.reading) == ("C007", Message.Reading.DONE)
    assert _codes(done) == [("F01", 15 if way == "panel" else 10), ("F02", 2), ("F04", 3)]


def test_only_the_previous_customers_values_are_emptied(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    _load(a)
    theirs = _word(a, "늘거름", "F04", "C007")
    common = _word(a, "웃거름", "F02", "")
    _word(a, "말", "포", "C007", kind=Word.Kind.UNIT, item="F03", ratio=2)

    def line(source: drafting.Source, **more: Any) -> drafting.Line:
        said = drafting.Source(1, "말")
        return drafting.Line(
            code="F01", qty=1, unit="포", price=1, evidence={"code": [said, source]}, **more
        )

    past = drafting.Source(past="L1")
    draft = drafting.Draft(
        customer=drafting.CustomerPick("C001"),
        lines=[
            line(past),
            line(drafting.Source(word=theirs)),
            line(drafting.Source(word=common)),
            line(past, fixed=["code"]),
            drafting.Line(
                code="F03",
                qty=6,
                unit="포",
                qty_raw=3,
                unit_raw="말",
                conversion="3말 → 6포",
            ),
        ],
    )
    with with_tenant(a.tenant):
        reread.forget(draft, "C007")
    assert [x.code for x in draft.lines] == [None, None, "F01", "F01", "F03"]
    assert [x.price for x in draft.lines[:2]] == [None, None]
    assert draft.lines[0].evidence["code"] == [drafting.Source(1, "말")]  # 원문 인용은 남는다
    assert (draft.lines[4].qty, draft.lines[4].unit, draft.lines[4].conversion) == (3, None, "")


def test_an_untouched_line_is_replaced_by_the_new_line_of_the_same_code() -> None:
    """인용이 겹치지 않아도 코드가 같으면 한 줄이다."""
    old = drafting.Line(
        raw="복합", code="F01", qty=10, evidence={"code": [drafting.Source(1, "복합")]}
    )
    new = drafting.Line(
        raw="비료", code="F01", qty=10, evidence={"code": [drafting.Source(2, "비료")]}
    )
    draft = drafting.Draft(lines=[old])
    reread.merge(draft, drafting.Draft(lines=[new]), ["복합 열 개", "비료 말이에요"])
    assert [(x.raw, x.code) for x in draft.lines] == [("비료", "F01")]
