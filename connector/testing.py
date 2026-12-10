"""시험용 도우미 자격 발급자. 키트가 kid 로 JWKS 를 기억하므로 시험 묶음 전체에서 키 하나만 쓴다."""

from django.conf import settings
from sandcorp_kit.auth.testing import FakeIssuer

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
