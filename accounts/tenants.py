"""운영자의 테넌트 관리: 시연 테넌트·첫 관리자 주소 바꾸기·정지·삭제(빈 테넌트만).

「빈 테넌트」는 허용 목록이다. 만들 때 저절로 생기는 행(초대, 초대됨 멤버십, 시연 멤버십)과
가만히 있어도 워커가 남기는 주기 작업 회차(`JobRun`), 장부 칸 맞추기만 눌러도 남는 머리 줄 읽기
일감과 칸 맞춤만 먼저 지우고(그 행을 가진 앱이 `disposable` 로 적는다), 감사 기록은 판정에서 빼고
남긴다.
그 밖에 테넌트를 가리키는 FK 모델(앱·키트, `on_delete` 가리지 않음)에
한 행이라도 있으면 지우지 않는다.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from datetime import UTC, datetime

from django.apps import apps
from django.contrib.auth.models import AbstractBaseUser
from django.db import models, transaction
from django.db.models import Exists, OuterRef, Q
from django.db.models.functions import Lower
from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.audit.record import Changes, record_change
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import Conflict, NotFound
from sandcorp_kit.core.models import Membership, Outbox, Tenant
from sandcorp_kit.jobs.models import JobRun
from sandcorp_kit.perm.models import Invite as LinkInvite
from sandcorp_kit.perm.models import Role, RoleAssignment
from sandcorp_kit.slack.handlers import TOPIC_INTERACTION
from sandcorp_kit.slack.posting import TOPIC_POST

from accounts import members
from accounts.models import Invite

DEMO = "demo"
"""`Tenant.settings` 의 시연 표시 — 첫 관리자를 운영자 자신으로 만든 테넌트."""

HELD = datetime(9999, 1, 1, tzinfo=UTC)
"""정지한 테넌트의 보낼 함 줄에 두는 다음 시도 시각 — 일꾼이 집지 않는다."""


def suspended(tenant: Tenant) -> bool:
    """정지 판정. `/t/<slug>/` 해석을 거치지 않는 입구(Slack 단추·받은 메일)가 쓴다 — 지금 값을
    DB 에서 읽는다."""
    return Tenant.objects.filter(pk=tenant.pk, status=Tenant.Status.SUSPENDED).exists()


def hold_outbox() -> int:
    """정지한 테넌트의 대기 줄을 붙잡고, 되살린 테넌트의 붙잡힌 줄을 놓는다. 바꾼 줄 수.

    Slack 단추 줄은 붙잡지 않는다 — 처리기가 거절하고 누른 사람에게 알려야 한다.
    붙잡았던 카드 게시 줄은 만료(`expires_at`)를 떼고 놓는다 — 정지가 길어도 올라간다."""
    pending = Outbox.objects.filter(status=Outbox.Status.PENDING)
    stopped = pending.filter(tenant__status=Tenant.Status.SUSPENDED, due_at__lt=HELD)
    held = stopped.exclude(topic=TOPIC_INTERACTION).update(due_at=HELD)
    back = pending.filter(tenant__status=Tenant.Status.ACTIVE, due_at=HELD)
    for row in back.filter(topic=TOPIC_POST):
        row.payload.pop("expires_at", None)
        row.save(update_fields=["payload"])
    released = back.update(due_at=now())
    return held + released


def outbox_step(worker_id: str) -> int:
    """`kit_worker` 한 바퀴 끝 — 그 바퀴에 다시 대기가 된 줄까지 다음 집기 전에 붙잡는다."""
    return hold_outbox()


def is_demo(tenant: Tenant) -> bool:
    return bool(tenant.settings.get(DEMO))


@transaction.atomic
def create_demo(*, slug: str, name: str, operator: AbstractBaseUser) -> Tenant:
    """시연 테넌트 — 초대 없이 운영자가 첫 관리자(소유자)다."""
    tenant = Tenant.objects.create(slug=slug, name=name, settings={DEMO: True})
    with with_tenant(tenant):
        membership = Membership.objects.create(
            tenant=tenant, user_id=operator.pk, status=Membership.Status.ACTIVE
        )
        role = Role.objects.get(tenant=None, key=Invite.Role.OWNER)
        RoleAssignment.objects.create(membership=membership, role=role, granted_by_id=operator.pk)
    return tenant


@transaction.atomic
def change_first_admin(tenant: Tenant, email: str, by: AbstractBaseUser | None) -> Invite:
    """받지 않은 첫 관리자 초대를 거두고 새 주소로 초대한다. 메일은 부른 쪽이 커밋 뒤 보낸다.

    이미 받았으면(걸린 소유자 초대가 없으면) `NotFound`.
    """
    with with_tenant(tenant):
        old = (
            Invite.objects.select_for_update()
            .filter(role=Invite.Role.OWNER, accepted_at__isnull=True, canceled_at__isnull=True)
            .first()
        )
        if old is None:
            raise NotFound("걸린 첫 관리자 초대 없음")
        if old.email != email.strip().lower():
            members.withdraw(old, by)
        return members.invite(email, Invite.Role.OWNER, by)


@transaction.atomic
def set_status(tenant: Tenant, status: Tenant.Status, by: AbstractBaseUser | None) -> None:
    """정지·되살리기. 정지 화면과 문 닫기는 키트(`tenant_forbidden`) 몫이고 자료는 그대로다.
    보낼 함은 키트 일꾼이 상태를 보지 않아 여기서 붙잡고 놓는다."""
    row = Tenant.objects.select_for_update().get(pk=tenant.pk)
    if row.status == status:
        return
    before = row.status
    row.status = status
    row.save(update_fields=["status"])
    hold_outbox()
    done = "suspended" if status == Tenant.Status.SUSPENDED else "restored"
    _record(row, done, {"status": [before, status.value]}, by)


# 빈 테넌트 판정에서 빼고 지울 때 함께 지우는 모델 → 행의 조건(None 이면 전부), 적은 차례로.
_disposable: dict[type[models.Model], Q | None] = {}


def disposable(model: type[models.Model], only: Q | None = None) -> None:
    """업무 자료가 아닌 행 — 위 앱이 적는다. `model` 은 `tenant` FK 를 가진다."""
    _disposable[model] = only


def _disposables() -> dict[type[models.Model], Q | None]:
    if not _disposable:
        raise RuntimeError("빈 테넌트와 함께 지울 행이 등록되지 않았습니다")
    return _disposable


def _references() -> Iterator[tuple[type[models.Model], str]]:
    """테넌트를 FK 로 가리키는 (모델, 칸) 전부 — 새 모델도 저절로 든다."""
    for model in apps.get_models(include_auto_created=True):
        for field in model._meta.concrete_fields:
            if field.is_relation and field.related_model is Tenant:
                yield model, field.name


def occupied(tenants: Sequence[Tenant]) -> set[str]:
    """`tenants` 가운데 비어 있지 않은 테넌트의 pk."""
    demo = [t.pk for t in tenants if is_demo(t)]
    found = Q()
    spare = _disposables()
    for model, field in _references():
        if model in (AuditEvent, Invite, LinkInvite, JobRun):  # 감사는 남기고 나머지는 함께 지운다
            continue
        rows = model._base_manager.filter(**{field: OuterRef("pk")})
        if model in spare:
            only = spare[model]
            if only is None:
                continue
            rows = rows.exclude(only)
        if model is Membership:  # 초대됨(취소 포함)과 시연 운영자는 들어온 사람이 아니다
            rows = (
                rows.exclude(status=Membership.Status.INVITED)
                .annotate(mail=Lower("user__email"))
                .exclude(
                    tenant_id__in=demo,
                    status=Membership.Status.ACTIVE,
                    mail__in=members.operator_emails(),
                )
            )
        found |= Q(Exists(rows))
    mine = Tenant.objects.filter(found, pk__in=[t.pk for t in tenants])
    return set(mine.values_list("pk", flat=True))


class NotEmpty(Conflict):
    """자료가 있는 테넌트는 지우지 않는다."""

    code = "tenant_not_empty"


@transaction.atomic
def delete_empty(tenant: Tenant, by: AbstractBaseUser | None) -> None:
    """빈 테넌트를 지운다. 자료가 있으면 `NotEmpty` — 아무것도 지우지 않는다.

    테넌트 행을 먼저 잠근다: 그 뒤에 커밋하려는 새 행은 FK 검사에서 기다렸다가 실패한다.
    """
    row = Tenant.objects.select_for_update().get(pk=tenant.pk)
    with with_tenant(row):
        # 초대 받아들이기(`members.accept`)와 같은 차례로 잠근다: 초대 → 멤버십.
        list(Invite.objects.select_for_update())
        list(Membership.objects.select_for_update().filter(tenant=row))
        if occupied([row]):
            raise NotEmpty("자료가 있어 지울 수 없습니다.")
        Invite.objects.all().delete()
        LinkInvite.objects.all().delete()  # `tenant` FK 가 PROTECT 다
        Membership.objects.filter(tenant=row).delete()
        JobRun.objects.filter(tenant=row).delete()
        for model, only in _disposables().items():
            rows = model._base_manager.filter(tenant=row)
            (rows if only is None else rows.filter(only)).delete()
        _record(row, "deleted", {"slug": [row.slug, None], "name": [row.name, None]}, by)
        row.delete()


def _record(tenant: Tenant, done: str, changes: Changes, by: AbstractBaseUser | None) -> None:
    record_change(
        f"accounts.tenant.{done}",
        target_type="kit_core.tenant",
        target_id=tenant.pk,
        changes=changes,
        meta={"by": by.pk if by else None},
        tenant_id=tenant.pk,
    )
