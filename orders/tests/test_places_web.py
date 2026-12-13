"""곳이 둘 이상인 주문 — 화면·Slack·장부·엑셀에서 지나는 길(#357)."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant

from accounts.testing import Seat, seat
from connector.models import Write
from intake import confirming
from orders import dispatch, reference, services
from orders.models import OrderLine
from orders.tests.test_customers import HEAD, _card, _fresh, _load, _page, _paste
from orders.tests.test_export import DATA, _confirm, _download
from orders.tests.test_export import _paste as _paste_one
from slack import cards

pytestmark = pytest.mark.usefixtures("recorded_drafts")

PLACES = "상토 10포 2층 회의실, 3층 로비, 5층 탕비실"
THREE = HEAD + f"[박말순] [오전 9:00] {PLACES}"
ASKED = "수량(2층 회의실·3층 로비·5층 탕비실 곳마다인지)"
NOON = datetime(2026, 12, 12, 12, 0, tzinfo=ZoneInfo("Asia/Seoul"))


@pytest.fixture
def seat_a(two_tenants: tuple[Seat, Seat]):  # type: ignore[no-untyped-def]
    a, _ = two_tenants
    with use_clock(FixedClock(NOON)):
        _load(a)
        yield a


def _post(who: Seat, m, action: str = "confirm", **fields: str):  # type: ignore[no-untyped-def]
    form = _card(who, _fresh(who, m)) | {"action": action} | fields
    return who.client.post(who.url(f"m/{m.pk}/"), form)


def _qtys(who: Seat, m) -> list[float]:  # type: ignore[no-untyped-def]
    with with_tenant(who.tenant):
        return [float(x.qty) for x in OrderLine.objects.filter(message=m)]


def test_unpicked_places_block_web_and_slack(seat_a: Seat) -> None:
    (m,) = _paste(seat_a, THREE)
    page = _page(seat_a, m)
    assert "수량 확인" in page and "3곳: 2층 회의실 · 3층 로비 · 5층 탕비실" in page
    blocked = _post(seat_a, m)
    assert blocked.status_code == 400 and ASKED in blocked.content.decode()
    with with_tenant(seat_a.tenant):
        assert confirming.confirm_draft(m.pk, seat_a.user, via="slack") == 1
        assert ASKED in str(cards.render_case(seat_a.tenant, m.pk))  # Slack 카드에 빠진 것
    assert _qtys(seat_a, m) == []


@pytest.mark.parametrize(("answer", "total"), [("each", 30), ("total", 10)])
def test_picked_once_stays_through_edits_and_hold(seat_a: Seat, answer: str, total: int) -> None:
    (m,) = _paste(seat_a, THREE)
    assert _post(seat_a, m, "add_line", **{"ask-places": answer}).status_code == 303
    assert _post(seat_a, m, "add_line", note="문 앞", customer="C002").status_code == 303
    assert _post(seat_a, m, "hold", delivery_date="2026-12-15").status_code == 303
    assert _card(seat_a, _fresh(seat_a, m))["ask-places"] == answer
    # 빈 줄 둘은 빼고 확인한다
    assert _post(seat_a, m, **{"drop-1": "1", "drop-2": "1"}).status_code == 303
    assert _qtys(seat_a, m) == [total]


def test_list_and_slack_name_the_number_of_places(seat_a: Seat) -> None:
    (m,) = _paste(seat_a, THREE)
    assert "× 3곳" not in _page(seat_a, m)
    assert _post(seat_a, m, "add_line", **{"ask-places": "each"}).status_code == 303
    assert "10포 × 3곳" in _page(seat_a, m)
    with with_tenant(seat_a.tenant):
        assert "10포 × 3곳" in str(cards.render_case(seat_a.tenant, m.pk))


def test_registering_the_customer_later_does_not_ask_again(seat_a: Seat) -> None:
    (m,) = _paste(seat_a, HEAD + f"[들녘농원] [오전 9:00] {PLACES}")
    assert _post(seat_a, m, "add_line", **{"ask-places": "each"}).status_code == 303
    form = _card(seat_a, _fresh(seat_a, m)) | {"step": "new"}
    assert seat_a.client.post(seat_a.url(f"m/{m.pk}/customer/"), form).status_code == 303
    assert _card(seat_a, _fresh(seat_a, m))["ask-places"] == "each"
    assert _post(seat_a, m, **{"drop-1": "1"}).status_code == 303
    assert _qtys(seat_a, m) == [30]


def test_draft_saved_before_the_question_opens_with_it(seat_a: Seat) -> None:
    (m,) = _paste(seat_a, THREE)
    with with_tenant(seat_a.tenant):
        del m.draft["asks"]
        draft = services.current_draft(m)
    assert draft.places_ask and len(draft.places_ask.words) == 3


def test_date_split_and_places_are_answered_one_by_one(seat_a: Seat) -> None:
    text = "박말순 고토 5포 본관, 별관 3층, 편옥자 상토 3포 12/18이나 12/19"
    (m,) = _paste(seat_a, HEAD + f"[박말순] [오전 9:00] {text}")
    with with_tenant(seat_a.tenant):
        assert [a.kind for a in services.current_draft(m).asks or ()] == ["date", "places", "split"]
    answers: dict[str, str] = {"customer": "C001"}
    for name, value in [
        ("delivery_date", "2026-12-18"),
        ("ask-split", "one"),
        ("ask-places", "each"),
    ]:
        assert _post(seat_a, m, **answers).status_code == 400
        answers[name] = value
    assert _post(seat_a, m, **answers).status_code == 303
    assert sorted(_qtys(seat_a, m)) == [6, 10]  # 상토의 곳은 알 수 없어 모든 줄(#428)


@pytest.mark.django_db(transaction=True)
def test_excel_waiting_write_and_dispatch_get_all_places_and_the_total() -> None:
    who = seat("alpha")
    with with_tenant(who.tenant):
        reference.replace(json.loads(DATA.read_text()))
    message = _paste_one(who, f"[박말순] [오전 9:00] {PLACES}")
    _confirm(who, message, timedelta(seconds=20), **{"ask-places": "each"})
    head, row = _download(who)
    cells = dict(zip(head, row, strict=True))
    assert (cells["받은 품목 글"], cells["수량"], cells["단위"]) == (PLACES, 30, "포")
    with with_tenant(who.tenant):
        job = Write.objects.select_related("job").get(message=message).job
        [line] = OrderLine.objects.filter(message=message)
        assert line.delivery_on is not None
        [sheet] = dispatch.board(line.delivery_on).lines  # 배차표
    assert sheet.row["qty"] == "30포"
    assert job is not None
    [written] = job.payload["lines"]
    assert (written["cells"]["item_raw"], float(written["cells"]["qty"])) == (PLACES, 30)


def test_each_line_result_is_shown_where_places_are_picked(seat_a: Seat) -> None:
    (m,) = _paste(seat_a, HEAD + "[박말순] [오전 9:00] 상토 10포 2층, 3층, 고토 5포 4층")
    assert "상토 10 → 20포" in _page(seat_a, m) and "석회고토 5 → 5포" in _page(seat_a, m)
    assert _post(seat_a, m, **{"ask-places": "each"}).status_code == 303
    assert sorted(_qtys(seat_a, m)) == [5, 20]
