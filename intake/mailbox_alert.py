"""메일 연결이 끊겼을 때(`needs_reconnect`) 관리자에게 알린다 — 연결마다 하루 한 번 메일.

키트 동기 신호 `mailbox.connection.invalidated` 를 전이 트랜잭션 안에서 받는다. 알림 줄은 그
트랜잭션에 쌓고(롤백되면 없다), 메일은 커밋 뒤 보낸다. 메일에 토큰·공급자 오류 본문은 없다.
"""

from __future__ import annotations

from datetime import timedelta
from urllib.parse import urlsplit

from django.db import transaction
from django.urls import reverse
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.mailbox import conf
from sandcorp_kit.mailbox.models import MailConnection

from accounts import mailing
from intake.ai import admin_emails
from intake.mailbox_link import PROVIDER_LABELS
from intake.models import MailboxAlert

ONCE_PER = timedelta(days=1)
SUBJECT = "메일 연결을 다시 해야 합니다"


def _absolute(path: str) -> str:
    """사이트 절대 주소 — 뿌리는 키트 `MAILBOX.RETURN_URL`(공급자 앱에 등록한 `/mailbox/back/`
    절대 주소)의 스킴·호스트(Slack 카드의 `site_origin` 과 같은 법)."""
    parts = urlsplit(conf.return_url())
    return f"{parts.scheme}://{parts.netloc}{path}"


def page_url(tenant: Tenant) -> str:
    """「관리 › 메일 연결」 화면의 절대 주소."""
    return _absolute(reverse("intake:mailbox", kwargs={"slug": tenant.slug}))


def _body(tenant: Tenant, line: MailConnection, reason: str) -> str:
    from intake.mailbox_page import REASONS, waiting

    label = PROVIDER_LABELS.get(line.provider, line.provider)  # type: ignore[call-overload]
    why = REASONS.get(reason, "공급자가 연결을 받지 않습니다")
    held = waiting(line.pk)
    stop = "다시 연결할 때까지 받기가 멈춥니다."
    if held.count:
        stop = (
            f"다시 연결할 때까지 받기가 멈추고 대기 답장 {held.count}통을 보내지 않습니다.\n"
            f"답장 상태: {_absolute(held.url)}"
        )
    return (
        f"{tenant.name}: 메일 연결 {line.address}({label})을 다시 연결해야 합니다. {why}.\n"
        f"{stop}\n"
        f"관리 › 메일 연결에서 [다시 연결]을 누르세요: {page_url(tenant)}"
    )


def on_invalidated(sender: object, connection: MailConnection, reason: str, **_: object) -> None:
    with with_tenant(connection.tenant):
        moment = now()
        recent = MailboxAlert.objects.filter(
            connection_id=connection.pk, mailed=True, at__gt=moment - ONCE_PER
        ).exists()
        alert = MailboxAlert.objects.create(
            connection_id=connection.pk, reason=reason, at=moment, mailed=not recent
        )
        if recent:
            return
        to, body = admin_emails(), _body(connection.tenant, connection, reason)
    tenant = connection.tenant

    def send() -> None:
        sent = mailing.send(
            SUBJECT, body, to, target_type="intake.mailboxalert", target_id=alert.pk,
            tenant_id=tenant.pk,
        )  # fmt: skip
        if not sent:  # 다음 끊김에 다시 보낸다
            with with_tenant(tenant):
                MailboxAlert.objects.filter(pk=alert.pk).update(mailed=False)

    transaction.on_commit(send)
