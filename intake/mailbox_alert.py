"""메일 연결이 끊겼을 때(`needs_reconnect`) 관리자에게 알린다 — 연결마다 하루 한 번 메일.

키트 동기 신호 `mailbox.connection.invalidated` 를 전이 트랜잭션 안에서 받는다. 알림 줄은 그
트랜잭션에 메일 일감과 함께 쌓고(롤백되면 없다), 메일은 worker 가 보낸다. 메일에 토큰·공급자 오류
본문은 없다.
"""

from __future__ import annotations

from datetime import timedelta
from urllib.parse import urlsplit

from django.urls import reverse
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import current_tenant, with_tenant
from sandcorp_kit.core.models import Membership, Outbox, Tenant
from sandcorp_kit.core.scopes import has_scope
from sandcorp_kit.mailbox import conf
from sandcorp_kit.mailbox.models import MailConnection
from sandcorp_kit.perm.effective import membership_scopes

from accounts import mailing
from intake.ai import ADMIN_ROLES
from intake.mailbox_link import PROVIDER_LABELS
from intake.models import MailboxAlert

ONCE_PER = timedelta(days=1)
SUBJECT = "메일 연결을 다시 해야 합니다"
MAIL_TOPIC = "intake.mailbox.alert_mail"


def _absolute(path: str) -> str:
    """사이트 절대 주소 — 뿌리는 키트 `MAILBOX.RETURN_URL`(공급자 앱에 등록한 `/mailbox/back/`
    절대 주소)의 스킴·호스트(Slack 카드의 `site_origin` 과 같은 법)."""
    parts = urlsplit(conf.return_url())
    return f"{parts.scheme}://{parts.netloc}{path}"


def page_url(tenant: Tenant) -> str:
    """「관리 › 메일 연결」 화면의 절대 주소."""
    return _absolute(reverse("intake:mailbox", kwargs={"slug": tenant.slug}))


def _body(tenant: Tenant, line: MailConnection, reason: str, *, fix: bool, see: bool) -> str:
    """`fix`·`see` — 받는 사람이 메일 연결 화면(`flow.manage`)·답장 상태 화면(`intake.paste`)을
    열 수 있나. 못 여는 사람에게는 열리지 않을 링크를 싣지 않는다(#148-41)."""
    from intake.mailbox_page import REASONS, waiting

    label = PROVIDER_LABELS.get(line.provider, line.provider)  # type: ignore[call-overload]
    why = REASONS.get(reason, "공급자가 연결을 받지 않습니다")
    held = waiting(line.pk, can_see=see)
    stop = "다시 연결할 때까지 받기가 멈춥니다."
    if held.count:
        stop = f"다시 연결할 때까지 받기가 멈추고 대기 답장 {held.count}통을 보내지 않습니다."
        stop += "".join(
            f"\n답장 상태 · {link.name} {link.count}통: {_absolute(link.url)}"
            for link in held.links
        )
    fixing = (
        f"관리 › 메일 연결에서 [다시 연결]을 누르세요: {page_url(tenant)}"
        if fix
        else "관리 › 메일 연결에서 [다시 연결]해야 합니다. 관리자에게 알려 주세요."
    )
    head = f"{tenant.name}: 메일 연결 {line.address}({label})을 다시 연결해야 합니다. {why}."
    return f"{head}\n{stop}\n{fixing}"


def _recipients() -> dict[str, tuple[bool, bool]]:
    """문맥 테넌트의 활성 소유자·관리자 메일 → (메일 연결 화면을 여나, 답장 상태 화면을 보나)."""
    held = Membership.objects.filter(tenant=current_tenant(), status=Membership.Status.ACTIVE)
    out: dict[str, tuple[bool, bool]] = {}
    for ms in held.filter(kit_roles__role__key__in=ADMIN_ROLES).select_related("user").distinct():
        email = getattr(ms.user, "email", "")
        if email:
            scopes = membership_scopes(ms.pk)
            out[email] = (has_scope(scopes, "flow.manage"), has_scope(scopes, "intake.paste"))
    return out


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
        groups: dict[tuple[bool, bool], list[str]] = {}
        for email, can in sorted(_recipients().items()):
            groups.setdefault(can, []).append(email)
        for n, ((fix, see), to) in enumerate(groups.items()):
            mailing.queue(
                MAIL_TOPIC,
                SUBJECT,
                _body(connection.tenant, connection, reason, fix=fix, see=see),
                to,
                target_type="intake.mailboxalert",
                target_id=alert.pk,
                key=f"{alert.pk}:{n}",
            )


def mail_undelivered(row: Outbox) -> None:
    """한 묶음이라도 갔거나 갈 수 있으면 그 받는 이들이 다음 끊김에 또 받지 않게 둔다."""
    alert = row.payload["target_id"]
    mails = Outbox.objects.filter(topic=MAIL_TOPIC, idempotency_key__startswith=f"{alert}:")
    if not mails.exclude(status=Outbox.Status.DEAD).exists():
        MailboxAlert.objects.filter(pk=alert).update(mailed=False)
