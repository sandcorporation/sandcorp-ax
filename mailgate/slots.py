"""메일 서비스 자리(키트 Slot). 어댑터 모듈은 import 하지 않는다 — 이름표는 점 경로."""

from django.conf import settings
from sandcorp_kit.core.ext import Slot, Slots

from mailgate.service import MailService

mail_service: Slot[MailService] = Slot(
    "mailgate.service",
    MailService,
    fake="fake",
    adapters={"fake": "mailgate.fake.FakeMailService"},
    # 설정에 서비스를 적지 않은 설치에서는 점검이 이 자리를 건너뛴다.
    active=lambda: bool(getattr(settings, "AX_MAIL_SERVICE", "")),
)

SLOTS = Slots("mailgate", [mail_service])
