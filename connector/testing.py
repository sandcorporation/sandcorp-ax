"""시험 도우미: 도우미 자격 발급자(키트가 kid 로 JWKS 를 기억하므로 키 하나만 쓴다)와 장부 맞춤."""

from collections.abc import Mapping

from django.conf import settings
from sandcorp_kit.auth.testing import FakeIssuer
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Tenant

from axhelper.excel import SheetMap
from connector import mapping
from connector.common_model import FIELDS
from connector.models import Job, Write

HELPER_IDP = FakeIssuer(
    settings.AX_HELPER_ISSUER,
    f"{settings.AX_HELPER_ISSUER}/jwks",
    audience=settings.HELPER_AUDIENCE,
)


def job_of(write: Write) -> Job:
    """엑셀 쓰기의 일감(엑셀 쓰기는 늘 있다 — CheckConstraint)."""
    assert write.job is not None
    return write.job


def bind(tenant: Tenant, sheets: Mapping[str, SheetMap]) -> None:
    """사본을 받기 전의 준비: `sheets` 를 확인된 맞춤으로 둔다(맞춤이 있는 종류는 그대로)."""
    with with_tenant(tenant):
        mapping.import_sheets(sheets)


def bind_all(tenant: Tenant, *kinds: str) -> None:
    """공용 모형의 칸을 모두 맞춘다(B열부터) — 사본을 직접 넣는 시험용."""
    columns = {k: {f.name: chr(ord("B") + n) for n, f in enumerate(FIELDS[k])} for k in kinds}
    bind(tenant, {k: SheetMap(tab=k, id_col="A", columns=columns[k]) for k in kinds})
