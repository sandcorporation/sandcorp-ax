"""주소 앞머리 `/t/<slug>/` 로 테넌트 후보를 낸다(키트 `TENANT_RESOLVERS` 의 하나).

직원 화면은 테넌트마다 주소가 갈린다. 다른 해석기(토큰 claim)와 값이 다르면 키트가
`tenant_mismatch` 로 막는다.
"""

import re

from django.http import HttpRequest
from sandcorp_kit.core.tenancy import TenantCandidate

SLUG = r"[a-z0-9][a-z0-9-]{0,62}"
"""주소 이름 꼴 — 고객사 만들기 폼도 이것으로 검사한다."""
_PATH = re.compile(rf"^/t/({SLUG})/")


def from_path(request: HttpRequest) -> TenantCandidate | None:
    match = _PATH.match(request.path_info)
    return TenantCandidate("path", match[1]) if match else None
