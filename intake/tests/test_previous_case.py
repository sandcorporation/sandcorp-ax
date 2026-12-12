"""재답장 건의 「앞서 받은 문의 건 보기」가 확인한 앞 건도 읽게 한다(#183): 확인한 건은 건 읽기 쪽
(문의 원문·보낸 답장, 고치기 없음), 열린 건은 확인할 건, 다른 테넌트·업무는 404."""

from __future__ import annotations

from sandcorp_kit.core.context import with_tenant

from accounts.testing import Seat
from connector.tests.test_reply_mail import ANSWER, _case, _confirm, _work
from intake.models import FlowDef, Message
from intake.tests import test_mail_in
from intake.tests.test_mail_in import FIELDS, KEY, _mail, _post

desk = test_mail_in.desk
FIRST = "상토 20포 견적 부탁드립니다."


def _replied(who: Seat) -> tuple[Message, Message]:
    """첫 문의를 확인해 답장이 나간 뒤 고객이 다시 쓴 건 — (앞 건, 재답장 건)."""
    first = _case(who, message_id="<first@example.com>")
    assert _confirm(who, first) == 303
    _work()
    again = _mail(
        who,
        subject="Re: 견적 문의드립니다",
        text="답 기다립니다.",
        in_reply_to="<first@example.com>",
    )
    assert _post(again) == 200
    with with_tenant(who.tenant):
        after = Message.objects.exclude(pk=first.pk).get()
        first.refresh_from_db()
    assert first.state == Message.State.CONFIRMED
    return first, after


def test_previous_confirmed_case_reads_inquiry_and_sent_reply(desk: tuple[Seat, Seat]) -> None:
    a, _ = desk
    first, after = _replied(a)
    page = a.client.get(a.url(f"w/{KEY}/") + f"?m={after.pk}").content.decode()
    link = f"/w/{KEY}/c/{first.pk}/"
    assert f'{link}">앞서 받은 문의 건 보기</a>' in page and f"?m={first.pk}" not in page

    r = a.client.get(a.url(f"w/{KEY}/c/{first.pk}/"))
    assert r.status_code == 200
    page = r.content.decode()
    assert FIRST in page and ANSWER in page and "Re: 견적 문의드립니다" in page
    assert "보낸 답장" in page and "확인됨" in page
    assert "<form" not in page.split('<section class="ax-view"', 1)[1]  # 읽기만


def test_case_page_sends_open_case_to_inbox(desk: tuple[Seat, Seat]) -> None:
    a, _ = desk
    first = _case(a)
    r = a.client.get(a.url(f"w/{KEY}/c/{first.pk}/"))
    assert r.status_code == 302 and r["Location"].endswith(f"/w/{KEY}/?m={first.pk}")


def test_case_page_is_closed_to_other_tenant_and_other_flow(desk: tuple[Seat, Seat]) -> None:
    a, b = desk
    first, _ = _replied(a)
    assert b.client.get(b.url(f"w/{KEY}/c/{first.pk}/")).status_code == 404
    assert b.client.get(a.url(f"w/{KEY}/c/{first.pk}/")).status_code in (403, 404)
    with with_tenant(a.tenant):
        FlowDef.objects.create(
            key="other_mail", name="다른 문의", source="mail", target="mail_reply", fields=FIELDS
        )
    assert a.client.get(a.url(f"w/other_mail/c/{first.pk}/")).status_code == 404
    assert a.client.get(a.url(f"w/{KEY}/c/01ZZZZZZZZZZZZZZZZZZZZZZZZ/")).status_code == 404
