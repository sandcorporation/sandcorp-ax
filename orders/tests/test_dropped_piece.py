"""한 조각에서 일부만 뺀 품목이 비고·엑셀·배차표에 그 품목만 남는다(#423)."""

import json
import re
from datetime import timedelta

import pytest
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant

from accounts.testing import seat
from intake import flows
from intake.tests.test_ledger_copy import T0
from orders import reference
from orders.models import OrderLine
from orders.tests.test_export import DATA, _download, _paste

TEXT = "[편옥자] [오전 9:00] 편옥자 원예용 상토 10포 지우개"
MOVED = "뺀 줄: 지우개"

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.usefixtures("recorded_drafts")]


def test_a_dropped_item_is_named_once_after_a_blocked_confirm_and_reopen() -> None:
    who = seat("alpha")
    with with_tenant(who.tenant):
        reference.replace(json.loads(DATA.read_text()))
    message = _paste(who, TEXT)
    with with_tenant(who.tenant):
        data = dict(flows.of(message).confirm_form(message).lists())
    url = who.url(f"m/{message.pk}/")
    blocked = who.client.post(url, data | {"drop-1": "1", "qty-0": ""})  # 남는 줄이 비어 막힌다
    assert blocked.status_code == 400
    card = blocked.content.decode()
    note = re.findall(r'name="note" class="sc-input" value="([^"]*)"', card)[0]
    # 막힌 화면은 뺀 줄을 비고 칸 밖에 보인다 — 빼기를 풀면 같이 사라진다(#432)
    assert MOVED not in note and card.count(MOVED) == 1

    # 저장(「줄 더하기」) 뒤 다시 연 화면 — 더한 빈 줄을 빼고 확인해도 뺀 품목은 한 번만 적힌다
    assert who.client.post(url, data | {"drop-1": "1", "action": "add_line"}).status_code == 303
    with with_tenant(who.tenant):
        message.refresh_from_db()
    note = message.draft["note"]
    assert note.count(MOVED) == 1 and note.endswith(MOVED)
    assert f'value="{note}"' in who.client.get(who.url()).content.decode()
    with with_tenant(who.tenant):
        saved = dict(flows.of(message).confirm_form(message).lists())
    with use_clock(FixedClock(T0 + timedelta(seconds=40))):
        assert who.client.post(url, saved | {"drop-1": "1"}).status_code == 303

    head, row = _download(who)
    assert dict(zip(head, row, strict=True))["비고"] == note
    with with_tenant(who.tenant):
        day = OrderLine.objects.get(message=message).delivery_on
    assert note in who.client.get(who.url(f"dispatch/?day={day}")).content.decode()
