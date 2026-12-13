"""테넌트 기준 자료: 불러오기 명령, 초안은 자기 테넌트 자료만 쓴다."""

import json
from pathlib import Path

import pytest
from django.core.management import CommandError, call_command
from sandcorp_kit.ai.providers import FakeProvider
from sandcorp_kit.core.context import with_tenant

from accounts.testing import Seat
from orders import evaluation, reference
from orders.models import Product
from orders.tests.test_intake_read import SUN, _fresh, _post, _sun_case, _two_lines, _work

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
    """같은 글·같은 AI 답이어도 거래처·품목 코드는 그 테넌트 자료에 있는 것만 남는다."""
    a, b = two_tenants
    call_command("load_reference", a.tenant.slug, str(DATA))
    found = []
    for seat in (a, b):
        fake = FakeProvider().script(_sun_case(), _two_lines())
        m = _post(seat, fake, SUN)
        _work(fake)
        _work(fake)
        draft = _fresh(seat, m).draft
        found.append((draft["customer"]["code"], [x["code"] for x in draft["lines"]]))
    assert found == [("C007", ["F01", "F02"]), (None, [None, None])]


def test_load_command_refuses_words_outside_the_demo(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    call_command("load_reference", a.tenant.slug, str(DATA))
    with pytest.raises(CommandError, match="시연 테넌트"):
        call_command("load_reference", a.tenant.slug, str(evaluation.REFERENCE))
    with with_tenant(a.tenant):
        assert Product.objects.count() == len(json.loads(DATA.read_text())["products"])
