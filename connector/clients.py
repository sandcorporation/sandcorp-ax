"""도우미 기계 자격 등록 — 자격 하나는 테넌트 하나에만."""

from __future__ import annotations

from django.conf import settings
from sandcorp_kit.auth.clients import ClientInfo, register_client
from sandcorp_kit.auth.models import ClientRoleAssignment
from sandcorp_kit.core.errors import Conflict
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.core.principal import Principal

ROLE = "helper"
SCOPE = "helper.run"


class OtherTenant(Conflict):
    code = "client_in_other_tenant"


def issuer() -> str:
    return str(settings.AX_HELPER_ISSUER)


def register(tenant: Tenant, client_id: str, *, principal: Principal) -> ClientInfo:
    taken = (
        ClientRoleAssignment.objects.filter(client__iss=issuer(), client__client_id=client_id)
        .exclude(tenant=tenant)
        .exists()
    )
    if taken:
        raise OtherTenant("이미 다른 테넌트에 배정된 자격이다")
    return register_client(
        issuer(), client_id, ROLE, principal=principal, tenant=tenant, name=f"도우미 {tenant.slug}"
    )
