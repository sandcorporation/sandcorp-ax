"""기계 자격의 테넌트는 서버가 자격에서 정한다(키트 `TENANT_RESOLVERS` 의 하나).

도우미가 보내는 값(본문·헤더)은 읽지 않는다. 자격 하나는 테넌트 하나에만 배정된다
(`connector.clients.register` 가 지킨다).
"""

from django.http import HttpRequest
from sandcorp_kit.auth.models import ClientRoleAssignment
from sandcorp_kit.auth.resource import ACCESS_TOKEN_ATTR
from sandcorp_kit.core.tenancy import TenantCandidate


def from_client(request: HttpRequest) -> TenantCandidate | None:
    access = getattr(request, ACCESS_TOKEN_ATTR, None)
    if access is None or not access.is_client:
        return None
    slugs = set(
        ClientRoleAssignment.objects.filter(
            client__iss=access.issuer.iss, client__client_id=access.client_id, client__active=True
        ).values_list("tenant__slug", flat=True)
    )
    return TenantCandidate("client", slugs.pop()) if len(slugs) == 1 else None
