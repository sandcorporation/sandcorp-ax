"""모든 건을 버린 묶음(메일 한 통·한 줄 붙여넣기)도 확인함 「버림」에서 찾아 되살린다(#125).
재답장의 「앞서 받은 문의 건 보기」가 버린 건을 가리키면
그 「버림」이 펼쳐지고 되살리기에 초점이 간다."""

from __future__ import annotations

from datetime import timedelta

import pytest
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant

from accounts.testing import Seat
from intake.models import MailHead, Message
from intake.tests import test_mail_in
from intake.tests.test_mail_in import KEY, T0, _mail, _post

pytestmark = pytest.mark.usefixtures("recorded_drafts")

desk = test_mail_in.desk


def _restore_form(page: str, message: Message) -> str:
    start = page.index(f"/m/{message.pk}/")
    return page[start : page.index("</form>", start)]


def _drop(who: Seat, message: Message) -> None:
    with use_clock(FixedClock(T0)):
        r = who.client.post(who.url(f"m/{message.pk}/"), {"action": "skip"})
        assert r.status_code == 303
        assert "되살리기" in who.client.get(r["Location"]).content.decode()  # 토스트는 한 번만


def test_dropped_single_mail_can_be_restored_after_reload(desk: tuple[Seat, Seat]) -> None:
    a, b = desk
    assert _post(_mail(a, message_id="<only@example.com>")) == 200
    with with_tenant(a.tenant):
        m = Message.objects.get()
    _drop(a, m)

    with use_clock(FixedClock(T0 + timedelta(hours=1))):
        page = a.client.get(a.url(f"w/{KEY}/")).content.decode()
    assert "버림 1</summary>" in page
    assert 'value="restore"' in _restore_form(page, m) and "되살리기</button>" in page
    assert "data-focus" not in _restore_form(page, m)  # 가리키지 않으면 접힌 채
    with use_clock(FixedClock(T0 + timedelta(hours=1))):
        assert f"/m/{m.pk}/" not in b.client.get(b.url(f"w/{KEY}/")).content.decode()

    with use_clock(FixedClock(T0 + timedelta(hours=1))):
        r = a.client.post(a.url(f"m/{m.pk}/"), {"action": "restore"})
    assert r.status_code == 303 and r["Location"].endswith(f"?m={m.pk}")
    with with_tenant(a.tenant):
        m.refresh_from_db()
    assert m.state == Message.State.PENDING
    page = a.client.get(r["Location"]).content.decode()
    assert "버림 " not in page and 'aria-current="true"' in page


def test_previous_link_to_dropped_case_opens_restore(desk: tuple[Seat, Seat]) -> None:
    """버린 지 오래된 건도 재답장의 「앞서 받은 문의 건 보기」로 가면 되살리기에 닿는다."""
    a, _ = desk
    assert _post(_mail(a, message_id="<first@example.com>")) == 200
    with with_tenant(a.tenant):
        before = Message.objects.get()
    _drop(a, before)
    reply = _mail(a, subject="Re: 견적 문의드립니다", in_reply_to="<first@example.com>")
    assert _post(reply) == 200
    with with_tenant(a.tenant):
        head = MailHead.objects.exclude(message_id="first@example.com").get()
        after = Message.objects.get(paste=head.paste_id)

    later = FixedClock(T0 + timedelta(days=30))
    with use_clock(later):
        page = a.client.get(a.url(f"w/{KEY}/") + f"?m={after.pk}").content.decode()
    assert f"?m={before.pk}" in page and f"/m/{before.pk}/" not in page  # 오래돼 목록엔 없다
    with use_clock(later):
        page = a.client.get(a.url(f"w/{KEY}/") + f"?m={before.pk}").content.decode()
    assert '<details class="ax-drop" open>' in page
    form = _restore_form(page, before)
    assert 'value="restore"' in form and "data-focus" in form


def test_dropped_one_line_paste_can_be_restored(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    with use_clock(FixedClock(T0)):
        assert a.client.post(a.url(), {"text": "상토 삼십포"}).status_code == 303
    with with_tenant(a.tenant):
        m = Message.objects.get()
    _drop(a, m)
    with use_clock(FixedClock(T0 + timedelta(days=1))):
        page = a.client.get(a.url()).content.decode()
    assert "버림 1</summary>" in page and 'value="restore"' in _restore_form(page, m)
    with use_clock(FixedClock(T0 + timedelta(days=8))):  # 이레가 지나면 목록에서 빠진다
        assert f"/m/{m.pk}/" not in a.client.get(a.url()).content.decode()
