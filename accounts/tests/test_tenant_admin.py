"""운영자의 테넌트 관리: 시연·첫 관리자 주소 바꾸기·정지·삭제(빈 테넌트만)."""

from typing import Any

import pytest
from django.apps import apps
from django.contrib.auth.models import User
from django.core import mail
from django.db import models, transaction
from django.test import Client, override_settings
from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Membership, Tenant
from sandcorp_kit.jobs import registry, runner
from sandcorp_kit.jobs.models import JobRun
from sandcorp_kit.perm.models import Invite as LinkInvite
from sandcorp_kit.perm.roles import role_keys

from accounts import members, tenants
from accounts.models import Invite
from accounts.testing import BROKEN_MAIL, seat
from axhelper.excel import SheetMap
from connector import headers
from connector.models import ColumnMap, Job, SheetBinding
from connector.testing import bind
from orders.models import Customer

OPS = "/ops/tenants/"
BOSS = "boss@garam.example.test"
RIGHT = "right@garam.example.test"

# 한 행만 있어도 지우지 않는 모델. 테넌트를 가리키는 모델이 새로 생기면 여기 더하고,
# 만들 때 저절로 생기는 행이면 `accounts/tenants.py` 의 판정을 먼저 정한다.
_LABELS = """
    accounts.Invite kit_audit.AuditEvent
    ax_slack.AlreadyShown ax_slack.SlackChannels
    connector.ColumnMap connector.Helper connector.Job connector.LedgerFile connector.ReplyMail
    connector.SheetBinding connector.SheetHeader connector.Snapshot connector.SnapshotRow
    connector.Write
    intake.FlowDef intake.FlowSettings intake.Handoff intake.LedgerEntry intake.MailHead
    intake.MailboxAlert intake.MailboxPoll intake.Message intake.Paste intake.PrintMark
    intake.Printout
    kit_ai.AiAuthored kit_ai.AiRun kit_ai.Proposal kit_ai.Rule kit_ai.RuleRun
    kit_auth.AuthorizationCode kit_auth.ClientRoleAssignment kit_auth.Consent
    kit_auth.GrantVersion kit_auth.RefreshTokenFamily
    kit_core.Membership kit_core.OpsSettingChange kit_core.OpsSettings kit_core.Outbox
    kit_core.ProcessedEvent kit_core.SlotBinding
    kit_jobs.JobRun kit_mailbox.MailConnectState kit_mailbox.MailConnection kit_perm.Invite
    kit_perm.Role
    kit_slack.SlackCard kit_slack.SlackInstallState kit_slack.SlackInstallation
    kit_storage.StoredFile
    kit_usage.UsageBucket kit_usage.UsageCounter kit_usage.UsageLimit kit_usage.UsageMigration
    kit_usage.UsageReservation
    mailgate.BlockedAddress mailgate.FilteredMail mailgate.ForwardingConfirmation
    mailgate.InboundAddress
    orders.Customer orders.OrderLine orders.Product orders.Word
    proposals.CustomerProposal proposals.ProposalMessage
"""
REFUSED = _LABELS.split()
# 아무 값으로는 DB 제약에 걸리는 칸.
VALID = {"connector.Write": {"target": "mail_reply"}}  # 엑셀 쓰기는 일감이 있어야 한다
# 거절하지 않는 셋: 초대(앱의 것과 키트의 링크 초대)는 함께 지우고, 감사는 남기고, `JobRun` 은
# 가만히 있는 고객사에도 워커가 남기는 주기 작업 회차라 자료가 아니다(함께 지운다).
# 칸 맞춤(설정)도 거절하지 않는다 — 빈 고객사와 함께 지운다(#387).
ALLOWED = (
    "accounts.Invite",
    "kit_perm.Invite",
    "kit_audit.AuditEvent",
    "kit_jobs.JobRun",
    "connector.SheetBinding",
    "connector.ColumnMap",
)
ONE_ROW = [m for m in REFUSED if m not in ALLOWED]


def _operator(client: Client) -> User:
    user = User.objects.create(username="ops@example.test", email="ops@example.test", is_staff=True)
    client.force_login(user)
    return user


def _create(client: Client, **extra: str) -> Any:
    return client.post(OPS, {"name": "가람 농자재", "slug": "garam", **extra})


def _act(client: Client, action: str, **extra: str) -> Any:
    return client.post(OPS, {"action": action, "tenant": "garam", **extra})


def _delete(client: Client, confirm: str = "가람 농자재") -> Any:
    return _act(client, "delete", confirm=confirm)


def _invites(tenant: Tenant) -> list[tuple[str, bool]]:
    with with_tenant(tenant):
        rows = Invite.objects.order_by("pk")
        return [(i.email, i.canceled_at is None) for i in rows]


def _has_delete(client: Client) -> bool:
    return 'data-open="delete-garam"' in client.get(OPS).content.decode()


def _one_row(model: type[models.Model], tenant: Tenant) -> None:
    """칸을 아무 값으로 채운 한 행. 다른 FK 는 없는 pk — 저장점을 되돌려 검사 전에 버린다."""
    values: dict[str, Any] = {}
    for f in model._meta.concrete_fields:
        if f.is_relation and f.related_model is Tenant:
            values[f.attname] = tenant.pk
        elif isinstance(f, models.AutoField) or f.has_default() or f.null:
            continue
        elif f.is_relation:
            values[f.attname] = (
                1 if isinstance(getattr(f, "target_field", None), models.AutoField) else "x"
            )
        elif f.choices:
            values[f.attname] = f.flatchoices[0][0]
        elif isinstance(f, models.DateTimeField):
            values[f.attname] = now()
        elif isinstance(f, models.DateField):
            values[f.attname] = now().date()
        elif isinstance(f, models.JSONField):
            values[f.attname] = {}
        elif isinstance(f, (models.IntegerField, models.DecimalField, models.FloatField)):
            values[f.attname] = 1
        elif isinstance(f, models.BooleanField):
            values[f.attname] = False
        elif isinstance(f, models.BinaryField):
            values[f.attname] = b"x"
        else:
            values[f.attname] = "x"
    values |= VALID.get(model._meta.label, {})
    model._base_manager.bulk_create([model(**values)])


def test_every_model_pointing_at_tenant_is_listed() -> None:
    found = sorted(
        model._meta.label
        for model in apps.get_models(include_auto_created=True)
        for f in model._meta.concrete_fields
        if f.is_relation and f.related_model is Tenant
    )
    assert found == sorted(REFUSED)


@pytest.mark.django_db
@pytest.mark.parametrize("label", ONE_ROW)
def test_one_row_keeps_the_tenant(label: str) -> None:
    tenant = members.create_tenant(slug="garam", name="가람", admin_email=BOSS, by=None)
    model = apps.get_model(label)
    with transaction.atomic():
        if model is Membership:  # 들어온 사람(초대됨이 아닌 멤버십)
            user = User.objects.create(username="in@example.test", email="in@example.test")
            Membership.objects.create(tenant=tenant, user=user, status=Membership.Status.ACTIVE)
        else:
            _one_row(model, tenant)
        assert tenants.occupied([tenant]) == {tenant.pk}
        with pytest.raises(tenants.NotEmpty):
            tenants.delete_empty(tenant, None)
        assert Tenant.objects.filter(pk=tenant.pk).exists()
        transaction.set_rollback(True)


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("email", "demo", "status"),
    [
        ("ops@example.test", False, Membership.Status.ACTIVE),  # 시연이 아닌 곳에 들어온 운영자
        ("ops@example.test", True, Membership.Status.DISABLED),
        ("staff@garam.example.test", True, Membership.Status.ACTIVE),  # 시연에 들어온 다른 사람
        ("staff@garam.example.test", False, Membership.Status.DISABLED),
    ],
)
def test_joined_people_keep_the_tenant(email: str, demo: bool, status: str) -> None:
    tenant = Tenant.objects.create(
        slug="garam", name="가람", settings={"demo": True} if demo else {}
    )
    user = User.objects.create(username=email, email=email)
    Membership.objects.create(tenant=tenant, user=user, status=status)
    assert tenants.occupied([tenant]) == {tenant.pk}


@pytest.mark.django_db
def test_first_admin_is_me_makes_a_demo_tenant(client: Client) -> None:
    ops = _operator(client)
    assert _create(client, me="on").status_code == 303
    tenant = Tenant.objects.get(slug="garam")
    membership = Membership.objects.get(tenant=tenant)
    assert (membership.user, membership.status) == (ops, "active")
    assert role_keys(membership) == ["owner"]
    assert tenant.settings["demo"] is True
    assert _invites(tenant) == [] and mail.outbox == []
    assert client.get("/t/garam/members/").status_code == 200
    page = client.get(OPS).content.decode()
    assert "시연" in page and "/t/garam" not in page  # 고객사 화면으로 가는 길이 없다
    assert _has_delete(client)
    assert _delete(client).status_code == 303
    assert not Tenant.objects.exists() and User.objects.filter(pk=ops.pk).exists()


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("extra", "why"),
    [
        ({"admin_email": "Ops@Example.test"}, "운영자 메일은 넣을 수 없습니다."),
        ({"admin_email": BOSS, "me": "on"}, "「첫 관리자는 나」를 켜면 비워 둡니다."),
        ({}, "필수 항목입니다."),
    ],
)
def test_first_admin_mail_rules(client: Client, extra: dict[str, str], why: str) -> None:
    _operator(client)
    response = _create(client, **extra)
    assert response.status_code == 200 and why in response.content.decode()
    assert not Tenant.objects.exists()


@pytest.mark.django_db
def test_change_first_admin_address(
    client: Client, django_capture_on_commit_callbacks: Any
) -> None:
    _operator(client)
    _create(client, admin_email=BOSS)
    tenant = Tenant.objects.get(slug="garam")
    wrong = User.objects.get(username=BOSS)
    (old,) = members.open_invites(BOSS)
    mail.outbox.clear()

    refused = _act(client, "email", email="ops@example.test")
    assert refused.status_code == 400 and "운영자 메일은" in refused.content.decode()
    assert _invites(tenant) == [(BOSS, True)] and mail.outbox == []

    assert _act(client, "email", email=RIGHT).status_code == 303
    assert _invites(tenant) == [(BOSS, False), (RIGHT, True)]
    assert [m.to for m in mail.outbox] == [[RIGHT]]
    assert members.open_invites(BOSS) == [] and members.accept_open(wrong, old.pk) is None
    with pytest.raises(members.Blocked):  # 목록을 읽은 뒤 거둔 초대
        members.accept(old, wrong)
    assert Membership.objects.get(user=wrong).status == "invited"

    assert _delete(client).status_code == 303  # 주소를 바꾼 빈 테넌트
    assert not Tenant.objects.exists() and not Membership.objects.exists()
    assert AuditEvent.objects.filter(action="accounts.invite.canceled").exists()
    gone = AuditEvent.objects.get(action="accounts.tenant.deleted")
    assert gone.tenant_id == tenant.pk


@pytest.mark.django_db
def test_no_address_change_after_accept(client: Client) -> None:
    _operator(client)
    _create(client, admin_email=BOSS)
    (made,) = members.open_invites(BOSS)
    assert members.accept_open(User.objects.get(username=BOSS), made.pk) is not None
    page = client.get(OPS).content.decode()
    assert "주소 바꾸기" not in page and 'data-open="delete-garam"' not in page
    assert _act(client, "email", email=RIGHT).status_code == 404
    assert _delete(client).status_code == 409
    assert Tenant.objects.filter(slug="garam").exists()
    assert _invites(Tenant.objects.get()) == [(BOSS, True)]  # 거절하면 아무것도 안 지운다


@pytest.mark.django_db
def test_tenant_whose_invite_mail_failed_is_deleted(
    client: Client, django_capture_on_commit_callbacks: Any
) -> None:
    _operator(client)
    broken = override_settings(EMAIL_BACKEND=BROKEN_MAIL)
    with broken, django_capture_on_commit_callbacks(execute=True):
        _create(client, admin_email=BOSS)
    failed = AuditEvent.objects.filter(action="mail.failed")
    assert failed.exists() and _has_delete(client)
    assert _delete(client, "가람").status_code == 400  # 이름이 다르다
    assert Tenant.objects.exists()
    assert _delete(client).status_code == 303
    assert not Tenant.objects.exists() and failed.exists()  # 감사는 남는다


@pytest.mark.django_db
def test_suspend_and_restore(client: Client) -> None:
    _operator(client)
    staff = seat("garam")
    Tenant.objects.filter(slug="garam").update(name="가람 농자재")

    assert _act(client, "suspend").status_code == 303
    blocked = staff.client.get(staff.url("members/"), headers={"accept": "text/html"})
    assert blocked.status_code == 403 and "회사 공간이 정지됐거나" in blocked.content.decode()
    assert Membership.objects.filter(tenant=staff.tenant).count() == 1
    assert "되살리기" in client.get(OPS).content.decode()

    assert _act(client, "restore").status_code == 303
    assert staff.client.get(staff.url("members/")).status_code == 200
    actions = AuditEvent.objects.filter(tenant_id=staff.tenant.pk, action__startswith="accounts.t")
    assert sorted(actions.values_list("action", flat=True)) == [
        "accounts.tenant.restored",
        "accounts.tenant.suspended",
    ]


@pytest.mark.django_db
@pytest.mark.parametrize("action", ["email", "suspend", "restore", "delete"])
@pytest.mark.parametrize("role", [Invite.Role.OWNER, Invite.Role.STAFF])
def test_only_operator_acts_on_tenants(role: str, action: str) -> None:
    who = seat("garam", role=role)
    response = _act(who.client, action, email=RIGHT, confirm=who.tenant.name)
    assert response.status_code == 403
    assert Tenant.objects.get(slug="garam").status == "active"


@pytest.mark.django_db
def test_tenant_with_only_ledger_mapping_records_is_empty(client: Client) -> None:
    """머리 줄 읽기·칸 맞춤 기록만 있으면 지우고, 거래처가 있으면 못 지운다(#387)."""
    _operator(client)
    _create(client, admin_email=BOSS)
    tenant = Tenant.objects.get(slug="garam")
    with with_tenant(tenant):
        headers.request()
    bind(tenant, {"customers": SheetMap(tab="거래처", id_col="A", columns={"name": "B"})})
    with transaction.atomic():
        with with_tenant(tenant):
            Customer.objects.create(code="C1", name="선우길")
        assert not _has_delete(client)
        assert _delete(client).status_code == 409
        transaction.set_rollback(True)
    assert _has_delete(client)
    assert _delete(client).status_code == 303
    assert not Tenant.objects.filter(slug="garam").exists()
    for model in (Job, SheetBinding, ColumnMap):
        assert not model._base_manager.filter(tenant_id=tenant.pk).exists()


@pytest.mark.django_db
def test_tenant_the_workers_periodic_jobs_ran_on_can_still_be_deleted(client: Client) -> None:
    _operator(client)
    _create(client, admin_email=BOSS)
    tenant = Tenant.objects.get(slug="garam")
    for job in registry.all_jobs():
        runner.run_now(job.key, "test")
    ran = JobRun.objects.filter(tenant=tenant)
    assert set(ran.values_list("status", flat=True)) == {JobRun.Status.OK}
    assert _has_delete(client)
    _delete(client)
    assert not Tenant.objects.filter(slug="garam").exists()
    assert not JobRun.objects.filter(tenant_id=tenant.pk).exists()


@pytest.mark.django_db
def test_tenant_with_a_link_invite_is_deleted(client: Client) -> None:
    """키트의 링크 초대는 테넌트를 `PROTECT` 로 가리킨다 — 테넌트보다 먼저 지운다."""
    _operator(client)
    _create(client, admin_email=BOSS)
    tenant = Tenant.objects.get(slug="garam")
    _one_row(LinkInvite, tenant)
    assert _delete(client).status_code == 303
    assert not Tenant.objects.filter(slug="garam").exists()
    assert not LinkInvite._base_manager.filter(tenant_id=tenant.pk).exists()
