"""새 초안(표시·물음·쓰이지 않은 원문)의 카드와 확인 길, 손으로 채우기(#442)."""

from datetime import UTC, datetime
from typing import Any

import pytest
from django.http import QueryDict
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant

from accounts.testing import Seat
from intake import confirming, flows, slack_card, slack_cases
from intake.models import Message
from orders import dispatch, reference, services
from orders import draft as drafting
from orders.models import OrderLine, Word
from orders.tests.test_confirm_box import _load, _messages

pytestmark = pytest.mark.usefixtures("recorded_drafts")

T0 = datetime(2026, 4, 14, 0, 0, tzinfo=UTC)
TEXT = "천기봉입니다\n복합 열포 내일 부탁해요\n늘 고맙습니다"


def seed(seat: Seat, draft: drafting.Draft, text: str = TEXT) -> Message:
    """붙여넣은 건 하나의 초안을 새 초안으로 바꾼다(읽기를 꽂는 것은 #443)."""
    _load(seat)
    old = {x.pk for x in _messages(seat)}
    with use_clock(FixedClock(T0)):
        assert seat.client.post(seat.url(), {"text": text}).status_code == 303
    [m] = [x for x in _messages(seat) if x.pk not in old]
    with with_tenant(seat.tenant):
        draft.original = draft.text = text
        draft.date = "2026-04-14"
        m.draft = drafting.draft_to_dict(draft)
        flows.save_draft(m, [])
    return m


def read_draft(**over: Any) -> drafting.Draft:
    line = drafting.Line(
        raw="복합",
        line_text="복합 열포 내일 부탁해요",
        item="복합",
        code="F01",
        qty=10,
        qty_raw=10,
        unit="포",
        unit_raw="포",
        marks={"code": drafting.MARK_AI},
        evidence={
            "code": [drafting.Source(2, "복합")],
            "qty": [drafting.Source(2, "열포")],
        },
    )
    draft = drafting.Draft(
        customer=drafting.CustomerPick("C004"),
        lines=[line],
        delivery_date="2026-04-15",
        date_flag="「내일」 → 4/15 수",
        evidence={
            "customer": [drafting.Source(1, "천기봉")],
            "delivery": [drafting.Source(2, "내일")],
        },
        unused=[drafting.Unused(3, "늘 고맙습니다", drafting.GREETING)],
    )
    for name, value in over.items():
        setattr(draft, name, value)
    return draft


def form(m: Message, seat: Seat, **extra: str) -> dict[str, Any]:
    """카드가 미리 채워 보내는 값 — 화면이 싣는 판까지."""
    with with_tenant(seat.tenant):
        m.refresh_from_db()
        sent: QueryDict = flows.of(m).confirm_form(m)
        data = {k: sent.getlist(k) for k in sent}
        data["draft-version"] = [flows.version(m)]
    return {**data, **extra}


def lines_of(seat: Seat) -> list[OrderLine]:
    with with_tenant(seat.tenant):
        return list(OrderLine.objects.order_by("ref"))


def test_marks_and_leftovers_are_confirmed_only_on_screen(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    greeting = [drafting.Unused(3, "늘 고맙습니다", drafting.GREETING)]
    cases: list[tuple[drafting.Draft, tuple[str, ...]]] = [
        (read_draft(), (drafting.MARK_AI,)),
        (read_draft(marks={"customer": drafting.MARK_SENDER}), ("보낸 사람", drafting.MARK_AI)),
        (
            read_draft(
                lines=[drafting.Line(code="F01", qty=1, unit="포")],
                unused=[*greeting, drafting.Unused(2, "석회도요", "모름")],
            ),
            (drafting.UNUSED_LABEL,),
        ),
    ]
    for draft, shown in cases:
        m = seed(a, draft)
        with with_tenant(a.tenant):
            m.refresh_from_db()
            card = slack_cases.case_of(m)
            assert card.screen == shown and not card.missing
            out = slack_card.case_card(card)
            assert out.buttons == ("screen", "hold") and "「내일」 → 4/15 수" in "\n".join(
                out.lines
            )
            assert confirming.confirm_draft(m.id, a.user, via="slack") == 1
            assert slack_card.press(card, "confirm", by="x", at=T0).effect == "fill"
    assert not lines_of(a)

    m = seed(a, read_draft(lines=[drafting.Line(code="F01", qty=1, unit="포")]))
    with with_tenant(a.tenant):
        m.refresh_from_db()
        assert confirming.confirm_draft(m.id, a.user, via="slack") == 0


def test_screen_confirm_needs_the_current_version_and_learns(
    two_tenants: tuple[Seat, Seat],
) -> None:
    a, _ = two_tenants
    m = seed(a, read_draft(note="내일 새벽에 두고 가세요(4/15)"))
    page = a.client.get(a.url()).content.decode()
    for shown in ("AI가 이음", "원문 「열포」", "원문 「천기봉」", "품목 찾기", "쓰이지 않은 원문"):
        assert shown in page
    for version in ("", "0000000000000000"):
        r = a.client.post(a.url(f"m/{m.id}/"), {**form(m, a), "draft-version": version})
        assert r.status_code == 303 and not lines_of(a)
        assert "바뀌" in a.client.get(r["Location"]).content.decode()

    assert a.client.post(a.url(f"m/{m.id}/"), form(m, a)).status_code == 303
    [line] = lines_of(a)
    assert (line.code, line.customer_code, str(line.delivery_on)) == ("F01", "C004", "2026-04-15")
    with with_tenant(a.tenant):
        assert Word.objects.filter(key="복합", code="F01", customer="C004").exists()
        # 읽기가 비고에 붙인 날짜는 배차표까지 그대로 간다
        [row] = dispatch.dispatch_rows(reference.current(), services.ledger_rows(), "2026-04-15")
    assert "내일 새벽에 두고 가세요(4/15)" in row["note"]


def test_a_value_the_staff_did_not_change_from_a_past_order_is_not_learned(
    two_tenants: tuple[Seat, Seat],
) -> None:
    a, _ = two_tenants
    draft = read_draft()
    draft.lines[0].marks = {"code": f"{drafting.MARK_PAST} 3/2"}
    draft.lines[0].raw = "지난번 그거"
    draft.lines[0].evidence["code"] = [drafting.Source(2, "지난번 그거")]
    m = seed(a, draft, "천기봉입니다\n지난번 그거 열포 내일\n늘 고맙습니다")
    assert a.client.post(a.url(f"m/{m.id}/"), form(m, a)).status_code == 303
    with with_tenant(a.tenant):
        assert not Word.objects.filter(kind=Word.Kind.ITEM, key="지난번그거").exists()

    draft = read_draft()
    draft.lines[0].marks = {"code": f"{drafting.MARK_PAST} 3/2"}
    m = seed(a, draft)
    changed = {"code-0": "F02"}  # 직원이 고쳤으면 배운다
    assert a.client.post(a.url(f"m/{m.id}/"), form(m, a, **changed)).status_code == 303
    with with_tenant(a.tenant):
        assert Word.objects.filter(key="복합", code="F02", customer="C004").exists()


def test_a_blank_draft_is_filled_by_hand(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    m = seed(a, drafting.Draft(), "천기봉 비료 좀")
    url = a.url(f"m/{m.id}/")
    added = {"customer": "C004", "action": "add_line"}
    assert a.client.post(url, form(m, a, **added)).status_code == 303
    values = {
        "code-0": "F01",
        "qty-0": "3",
        "unit-0": "포",
        "delivery_date": "2026-04-16",
    }
    assert a.client.post(url, form(m, a, **values)).status_code == 303
    [line] = lines_of(a)
    assert (line.code, line.customer_code) == ("F01", "C004") and line.qty == 3


def test_more_than_twenty_lines_are_all_saved(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    codes = [p for p in ("F01", "F02", "F03", "F04") for _ in range(6)][:21]
    lines = [drafting.Line(code=c, qty=i + 1, unit="포") for i, c in enumerate(codes)]
    m = seed(a, read_draft(lines=lines))
    assert a.client.post(a.url(f"m/{m.id}/"), form(m, a)).status_code == 303
    assert len(lines_of(a)) == 21


def test_a_question_shows_choices_and_the_reply_and_is_dropped_when_answered(
    two_tenants: tuple[Seat, Seat],
) -> None:
    a, _ = two_tenants
    line = drafting.Line(
        raw="비료",
        item="비료",
        qty=2,
        unit="포",
        item_cands=["F01", "F02"],
        questions=[
            drafting.Question("code", "어느 비료인가요?", ["F01", "F02"], "어느 것 드릴까요?")
        ],
    )
    m = seed(a, read_draft(lines=[line]))
    page = a.client.get(a.url()).content.decode()
    for shown in ("어느 비료인가요?", "어느 것 드릴까요?", 'data-value="F02"'):
        assert shown in page
    picked = {"code-0": "F02", "action": "add_line"}
    assert a.client.post(a.url(f"m/{m.id}/"), form(m, a, **picked)).status_code == 303
    with with_tenant(a.tenant):
        m.refresh_from_db()
    assert not m.draft["lines"][0]["questions"] and m.draft["lines"][0]["code"] == "F02"


def test_photo_and_more_orders_are_said_on_the_card_and_slack(
    two_tenants: tuple[Seat, Seat],
) -> None:
    a, _ = two_tenants
    draft = read_draft(photo=True, more=True)
    draft.evidence["photo"] = [drafting.Source(3, "늘 고맙습니다")]
    m = seed(a, draft)
    page = a.client.get(a.url()).content.decode()
    with with_tenant(a.tenant):
        m.refresh_from_db()
        said = "\n".join(slack_card.case_card(slack_cases.case_of(m)).lines)
    for shown in ("사진이 있습니다.", "사진은 읽지 않았습니다", "추가 주문이 있다고 합니다."):
        assert shown in page and shown in said


def test_a_unit_filled_by_itself_is_shown_without_blocking(
    two_tenants: tuple[Seat, Seat],
) -> None:
    a, _ = two_tenants
    draft = read_draft()
    draft.lines[0].unit_flag = "단위 없음 — 단가표 단위(포)로 채움"
    m = seed(a, draft)
    assert draft.lines[0].unit_flag in a.client.get(a.url()).content.decode()
    with with_tenant(a.tenant):
        m.refresh_from_db()
        assert not slack_cases.case_of(m).missing
