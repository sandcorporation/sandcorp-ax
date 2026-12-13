"""카드의 거래처 부분과 [같음]·[장부에 쓰기] — 가짜 Slack 으로(명세 #215 시나리오 3·6·7)."""

from __future__ import annotations

import pytest
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.perm.models import RoleAssignment
from sandcorp_kit.slack import fake, service
from sandcorp_kit.slack.models import SlackCard

from accounts.testing import Seat, seat
from axhelper.excel import SheetMap
from connector import api
from connector.models import Helper, Job
from connector.testing import bind
from intake.models import FlowSettings, Message
from orders import reference
from proposals.models import CustomerProposal
from slack.cards import CASE
from slack.models import SlackChannels
from slack.tests.test_buttons import _press, _said, a  # noqa: F401
from slack.tests.test_cards import TOKEN, WORK, _buttons, _card, _lines, _paste, _work

pytestmark = pytest.mark.usefixtures("recorded_drafts")

HEAD = "--------------- 2026년 4월 14일 화요일 ---------------\n"
NEW = HEAD + "[들녘농원] [오전 9:00] 상토 10포"
SAME = HEAD + "[들녘농원] [오전 9:00] 상토 10포 010-0000-1001"
OWNER, SECOND = "U0OWNER", "U0SECOND"
CUSTOMERS = SheetMap(tab="거래처", id_col="A", columns={"name": "B"})


@pytest.fixture(autouse=True)
def _fake() -> object:
    fake.reset()
    yield
    fake.reset()


@pytest.fixture
def shop(a: Seat) -> Seat:  # noqa: F811
    """도우미가 붙은 테넌트. 관리 권한자 둘과 권한 없는 직원(`STAFF`)이 Slack 에 있다."""
    space = fake.WORKSPACES[TOKEN]
    fake.add_user(space, OWNER, email=a.user.email)
    second = seat("alpha", email="second@alpha.example.test")
    fake.add_user(space, SECOND, email=second.user.email)
    with with_tenant(a.tenant):
        FlowSettings.objects.create(flow="orders", ai_enabled=False)
        Helper.objects.create(client_id="helper", seen_at=now())
    return a


def _customer_copy(who: Seat) -> None:
    """거래처 사본에 코드가 있어야 다음 코드를 제안한다."""
    row = {"row": 2, "id": "C007", "values": {"name": "선우길"}}
    bind(who.tenant, {"customers": CUSTOMERS})
    with with_tenant(who.tenant):
        api.do_snapshot("customers", {"digest": "d1", "rows": [row]})


def _up(who: Seat, text: str = NEW) -> Message:
    [message] = _paste(who, text)
    _work()
    return message


def _proposal(who: Seat) -> CustomerProposal:
    with with_tenant(who.tenant):
        return CustomerProposal.objects.get()


def _jobs(who: Seat) -> int:
    with with_tenant(who.tenant):
        return Job.objects.filter(payload__sheet="customers").count()


def test_two_people_pressing_write_make_one_job(shop: Seat) -> None:
    _customer_copy(shop)
    m = _up(shop)
    card = _card(shop, m)
    assert _buttons(card) == ["장부에 쓰기", "넘길 일로 보류", "웹에서 열기"]
    assert "거래처: *새 거래처* — 들녘농원" in _lines(card)
    assert any(line.endswith("코드 제안 C008") for line in _lines(card))

    _press(shop, m, "write", user=OWNER)
    _press(shop, m, "write", user=SECOND, at=4)

    assert _jobs(shop) == 1
    assert _proposal(shop).state == "writing"
    assert _said(OWNER) == []
    assert _said(SECOND) == ["이미 쓰는 중입니다 · owner 09:03"]
    card = _card(shop, m)
    assert "쓰는 중 · owner 09:03 장부에 쓰기 · C008" in _lines(card)
    assert "장부에 쓰기" not in _buttons(card)


def test_write_without_scope_tells_only_the_presser(shop: Seat) -> None:
    _customer_copy(shop)
    m = _up(shop)

    _press(shop, m, "write")

    assert _said() == ["권한 없음 · 거래처 장부 쓰기 권한이 필요합니다"]
    assert _card(shop, m).updates == 0
    assert _proposal(shop).state == "proposed"
    assert _jobs(shop) == 0


def test_write_without_helper_is_refused(shop: Seat) -> None:
    _customer_copy(shop)
    m = _up(shop)
    with with_tenant(shop.tenant):
        Helper.objects.all().delete()

    _press(shop, m, "write", user=OWNER)

    assert _said(OWNER) == ["도우미 없음"]
    assert _proposal(shop).state == "proposed"


def test_blank_code_card_has_no_write_button(shop: Seat) -> None:
    m = _up(shop)
    card = _card(shop, m)
    assert _buttons(card) == ["웹에서 채우기", "넘길 일로 보류", "웹에서 열기"]
    assert any(line.endswith("코드 빈칸") for line in _lines(card))


def test_same_button_matches_the_candidate(shop: Seat) -> None:
    m = _up(shop, SAME)
    card = _card(shop, m)
    assert _buttons(card) == ["같음", "넘길 일로 보류", "웹에서 열기"]
    assert any(line.startswith("거래처: *박말순(C001)과 같음* — ") for line in _lines(card))

    _press(shop, m, "same")

    assert _proposal(shop).state == "matched"
    assert _said() == []
    card = _card(shop, m)
    assert "맞춤 끝 · 박말순(C001) · 김직원 09:03" in _lines(card)
    assert "같음" not in _buttons(card)


def test_same_without_confirm_scope_is_refused(shop: Seat) -> None:
    m = _up(shop, SAME)
    with with_tenant(shop.tenant):
        RoleAssignment.objects.filter(membership__user__first_name="김직원").delete()

    _press(shop, m, "same")

    assert _said() == ["권한이 없습니다"]
    assert _proposal(shop).state == "proposed"


def test_other_tenant_proposal_cannot_be_pressed(shop: Seat) -> None:
    _customer_copy(shop)
    m = _up(shop)
    other = seat("bravo")
    fake.workspace("xoxb-T0BRAVO", "T0BRAVO", channels=(WORK,)).seq = 100  # ts 가 겹치지 않게
    with with_tenant(other.tenant):
        reference.replace({"customers": [], "products": [], "vague": []})
        FlowSettings.objects.create(flow="orders", ai_enabled=False)
        service.store_installation(other.tenant, team_id="T0BRAVO", bot_token="xoxb-T0BRAVO")
        SlackChannels.objects.create(work_channel_id=WORK, work_channel_name="주문")
    _customer_copy(other)
    _paste(other, NEW)
    _work()
    theirs = _proposal(other)
    with with_tenant(other.tenant):
        card = SlackCard.objects.get(target_kind=CASE)

    # alpha 사람이 bravo 카드의 채널·ts 로 누른다
    _press(shop, m, "write", user=OWNER, channel=card.channel, ts=str(card.ts))

    with with_tenant(other.tenant):
        assert CustomerProposal.objects.get(pk=theirs.pk).state == "proposed"
    assert _proposal(shop).state == "proposed"
    assert _jobs(shop) == _jobs(other) == 0
