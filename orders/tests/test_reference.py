"""테넌트 기준 자료: 불러오기 명령, 초안은 자기 테넌트 자료만 쓴다."""

import json
from pathlib import Path

from django.core.management import call_command
from sandcorp_kit.core.context import with_tenant

from accounts.testing import Seat
from intake.models import Paste
from orders import reference, services
from orders.models import Product

DATA = Path(__file__).parent / "data" / "reference.json"


def test_load_command_fills_only_that_tenant(two_tenants: tuple[Seat, Seat]) -> None:
    a, b = two_tenants
    call_command("load_reference", a.tenant.slug, str(DATA))
    call_command("load_reference", a.tenant.slug, str(DATA))  # 다시 불러도 통째로 바뀐다
    with with_tenant(a.tenant):
        ref = reference.current()
        assert Product.objects.count() == len(json.loads(DATA.read_text())["products"])
    with with_tenant(b.tenant):
        assert reference.current() == type(ref)()
    pack = ref.pack("M04")
    assert pack is not None and (pack.per, pack.piece) == (100, "개")
    assert ref.vague[0].why == "색으로 부른 품목"


def test_drafts_use_own_tenant_reference(two_tenants: tuple[Seat, Seat]) -> None:
    a, b = two_tenants
    call_command("load_reference", a.tenant.slug, str(DATA))
    text = "[선우길] [오전 5:50] 상토 삼십포\n[반영순] [오전 7:02] 진딧물약 세병 오늘 꼭"
    with with_tenant(a.tenant):
        ours = services.drafts(Paste.objects.create(text=text))
    with with_tenant(b.tenant):
        theirs = services.drafts(Paste.objects.create(text=text))
    assert [(d.customer.code, d.lines[0].code) for d in ours] == [("C007", "M05"), ("C010", "P02")]
    assert [(d.customer.code, [x.code for x in d.lines]) for d in theirs] == [(None, [None])] * 2
