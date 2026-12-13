"""넘길 일: 보류한 건이 오고, 처리함 표시를 한다(#31)."""

from datetime import timedelta

import pytest
from django.contrib.auth.models import User
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant

from accounts.testing import Seat
from intake.models import Handoff, Message
from orders.tests.test_confirm_box import BATCH, T0, _form, _load, _messages

pytestmark = pytest.mark.usefixtures("recorded_drafts")


def test_held_message_goes_to_handoffs_and_can_be_marked_done(
    two_tenants: tuple[Seat, Seat],
) -> None:
    a, b = two_tenants
    _load(a)
    with use_clock(FixedClock(T0)):
        a.client.post(a.url(), {"text": BATCH})
        first, second, _ = _messages(a)
        inbox = a.client.get(a.url(f"?m={first.id}")).content.decode()
        assert ">넘길 일로 보류</button>" in inbox  # 단추 이름에 넘길 곳이 보인다(#50)
        a.client.post(a.url(f"m/{first.id}/"), {"action": "hold"})
        assert "보류해 넘길 일에 올렸습니다." in a.client.get(a.url()).content.decode()
        a.client.post(a.url(f"m/{second.id}/"), {"action": "hold"})

    page = a.client.get(a.url("handoffs/")).content.decode()
    assert "<strong>보류</strong>" in page and "상토 삼십포" in page and "진딧물약 세병" in page
    with with_tenant(a.tenant):
        held = Handoff.objects.get(message=first)
    assert (held.customer, held.done_at) == ("선우길", None)
    link = f'<a href="/t/{a.tenant.slug}/w/orders/?m={first.id}&amp;from=list">1번 선우길</a>'
    assert f"{link} · 건 보류" in page  # 목록에서 연 건처럼 제목에 초점(#152)

    assert b.client.post(b.url("handoffs/"), {"id": str(held.pk)}).status_code == 404
    with use_clock(FixedClock(T0)):
        assert a.client.post(a.url("handoffs/"), {"id": str(held.pk)}).status_code == 303
    page = a.client.get(a.url("handoffs/")).content.decode()
    assert page.count('<span class="ok">넘겼음</span>') == 1
    assert page.count(">넘겼음 표시</button>") == 1  # 아직 안 한 것만 단추

    with use_clock(FixedClock(T0)):  # 보류했던 건을 확인하면 그 넘길 일도 처리함
        assert a.client.post(a.url(f"m/{second.id}/"), _form(second)).status_code == 303
    with with_tenant(a.tenant):
        assert not Handoff.objects.filter(to=Handoff.HELD, done_at=None).exists()
    page = a.client.get(a.url("handoffs/")).content.decode()
    assert f'<a href="/t/{a.tenant.slug}/w/orders/writes/">2번 반영순</a> · 건 확인됨' in page


def test_held_handoff_customer_follows_list_title(two_tenants: tuple[Seat, Seat]) -> None:
    """넘길 일 줄의 거래처는 목록 줄 제목과 같은 규칙: 초안 거래처 → 후보 → 보낸 사람(#69)."""
    a, _ = two_tenants
    _load(a)
    with use_clock(FixedClock(T0)):
        a.client.post(a.url(), {"text": "사장님 박말순이요 상토 삼십포 내일 보내주세요"})
        (m,) = _messages(a)
        a.client.post(a.url(f"m/{m.id}/"), {"action": "hold"})
    with with_tenant(a.tenant):
        assert Handoff.objects.get(message=m).customer == "박말순"
    assert "거래처 없음" not in a.client.get(a.url("handoffs/")).content.decode()


def test_marked_done_can_be_undone(two_tenants: tuple[Seat, Seat]) -> None:
    """처리함 표시 뒤 알림과 되돌리기, 처리한 건 목록에서도 되돌린다(#95)."""
    a, b = two_tenants
    _load(a)
    with use_clock(FixedClock(T0)):
        a.client.post(a.url(), {"text": BATCH})
        first, _, _ = _messages(a)
        a.client.post(a.url(f"m/{first.id}/"), {"action": "hold"})
    with with_tenant(a.tenant):
        held = Handoff.objects.get(message=first)
    form = {"id": str(held.pk)}
    reopen = (
        '<input type="hidden" name="id" value="%d">'
        '<button type="submit" name="action" value="reopen"'
    )

    with use_clock(FixedClock(T0)):
        a.client.post(a.url("handoffs/"), form)
    page = a.client.get(a.url("handoffs/")).content.decode()
    assert "보류 선우길 넘겼음으로 표시했습니다." in page
    assert page.count(reopen % held.pk) == 2  # 알림과 처리한 줄
    assert ">되돌리기</button>" in page

    assert b.client.post(b.url("handoffs/"), form | {"action": "reopen"}).status_code == 404
    assert a.client.post(a.url("handoffs/"), form | {"action": "reopen"}).status_code == 303
    with with_tenant(a.tenant):
        held.refresh_from_db()
    assert (held.done_at, held.done_by) == (None, None)
    page = a.client.get(a.url("handoffs/")).content.decode()
    assert "보류 선우길 넘겼음 표시를 되돌렸습니다." in page
    assert reopen % held.pk not in page and ">넘겼음 표시</button>" in page

    with use_clock(FixedClock(T0)):
        a.client.post(a.url("handoffs/"), form)
    a.client.get(a.url("handoffs/"))  # 알림은 한 번만
    page = a.client.get(a.url("handoffs/")).content.decode()
    assert page.count(reopen % held.pk) == 1  # 처리한 건 목록에서도


def test_linked_handoff_is_listed_even_past_the_limit(two_tenants: tuple[Seat, Seat]) -> None:
    """거래처 상세의 링크(`?h=`)가 가리키는 줄은 최근 50건 밖이어도 그린다(#239)."""
    a, b = two_tenants
    _load(a)
    with use_clock(FixedClock(T0)):
        a.client.post(a.url(), {"text": BATCH})
        first, _, _ = _messages(a)
    with with_tenant(a.tenant):
        old, *_ = [
            Handoff.objects.create(
                message=first, to=Handoff.HELD, text="상토", reason="보류",
                done_at=T0 + timedelta(minutes=i),
            )
            for i in range(51)
        ]  # fmt: skip
    row = f'id="h-{old.pk}"'
    assert row not in a.client.get(a.url("handoffs/")).content.decode()
    page = a.client.get(a.url(f"handoffs/?h={old.pk}")).content.decode()
    assert page.count(row) == 1 and page.count('<li id="h-') == 51

    other = b.client.get(b.url(f"handoffs/?h={old.pk}"))
    assert other.status_code == 200 and row not in other.content.decode()
    assert a.client.get(a.url("handoffs/?h=x")).status_code == 200


def test_held_handoff_names_whoever_held_it_even_if_another_decided(
    two_tenants: tuple[Seat, Seat],
) -> None:
    from intake import views

    a, _ = two_tenants
    _load(a)
    with use_clock(FixedClock(T0)):
        a.client.post(a.url(), {"text": BATCH})
        first, *_ = _messages(a)
        a.client.post(a.url(f"m/{first.id}/"), {"action": "hold"})
    other = User.objects.create(username="kim@example.test", email="kim@example.test")
    with with_tenant(a.tenant):
        Message.objects.filter(pk=first.pk).update(decided_by=other)
        held = Handoff.objects.select_related("message").get(message=first, to=Handoff.HELD)
        assert views._handoff_row(held).by == "owner"  # 보류한 사람(주인 메일 앞부분)
