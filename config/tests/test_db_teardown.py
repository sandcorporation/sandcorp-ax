"""transactional 시험의 뒤처리(키트 `db_testing`)가 이 앱의 보통 쓰기를 쓴 표만 비워 끝낸다."""

import pytest
from django.contrib.auth.models import User
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.db_testing import assert_fast_teardown
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.perm.models import Role

from accounts import members
from intake import flows, services
from orders.flow import OrderFlow


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("recorded_drafts")
def test_everyday_writes_end_in_the_fast_teardown() -> None:
    # `migrate` 끝(post_migrate)이 넣은 전역 역할이 테넌트 표를 가리킨다 — 비우기가
    # `TRUNCATE … CASCADE` 면 테넌트를 비울 때 이 행도 지워진다. 이 행이 없으면 아래 단언이
    # 그것을 잡지 못한다. 전체 flush 뒤에도 다시 생기는 행이라 시험 순서에 기대지 않는다.
    assert Role._meta.get_field("tenant").related_model is Tenant
    assert Role._base_manager.filter(tenant=None).exists()
    email = "owner@alpha.example.test"

    with assert_fast_teardown():
        tenant = members.create_tenant(slug="alpha", name="alpha 상사", admin_email=email, by=None)
        user = User.objects.get(username=email)
        (invited,) = members.open_invites(email)
        members.accept(invited, user)  # 멤버십과 역할 부여
        with with_tenant(tenant):
            flow = flows.find(OrderFlow.key)
            services.receive_paste("[김영수] [오전 9:00] 상토 10포", user, flow)
