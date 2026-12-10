"""메일 발송이 실패해도 일은 끝나고 화면은 정상 — 실패는 기록에 남고 초대는 다시 보낼 수 있다."""

import re
from typing import Any

import pytest
from django.contrib.auth.models import User
from django.core import mail
from django.test import Client, override_settings
from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.core.models import Tenant

from accounts.testing import BROKEN_MAIL, Seat

NEW = "newbie@alpha.example.test"


def _alert(page: str) -> tuple[str, str, bool] | None:
    """메일 결과 알림(sc-alert): (꼴, 글, 다시 보내기 단추 있음)."""
    found = re.search(
        r'<div class="sc-alert( sc-alert--error)? ax-alert" data-mail[^>]*>(.*?)</div>', page, re.S
    )
    if found is None:
        return None
    body = found.group(2)
    text = re.search(r"<span>(.*?)</span>", body, re.S)
    assert text is not None
    return ("error" if found.group(1) else "ok", text.group(1), 'value="resend"' in body)


def _failed() -> list[str]:
    return list(
        AuditEvent.objects.filter(action="mail.failed").values_list("target_type", flat=True)
    )


@pytest.mark.django_db
def test_tenant_made_even_if_invite_mail_fails(
    client: Client, django_capture_on_commit_callbacks: Any
) -> None:
    ops = User.objects.create(username="ops@example.test", email="ops@example.test", is_staff=True)
    client.force_login(ops)
    form = {"name": "가람 농자재", "slug": "garam", "admin_email": "boss@garam.example.test"}
    with override_settings(EMAIL_BACKEND=BROKEN_MAIL):
        with django_capture_on_commit_callbacks(execute=True):
            r = client.post("/ops/tenants/", form)
        assert r.status_code == 303
        assert Tenant.objects.filter(slug="garam").exists()
        assert _failed() == ["accounts.invite"]
        page = client.get("/ops/tenants/").content.decode()
        assert 'value="resend"' in page  # 첫 관리자 초대를 다시 보낼 단추
        assert _alert(page) == (
            "error",
            "테넌트 「가람 농자재」를 만들었습니다."
            " boss@garam.example.test 에 초대 메일을 보내지 못했습니다.",
            True,  # 알림 안에 다시 보내기 길
        )
        r = client.post("/ops/tenants/", {"action": "resend", "tenant": "garam"})
        failed = _alert(client.get("/ops/tenants/").content.decode())
        assert failed is not None and failed[0] == "error"
    r = client.post("/ops/tenants/", {"action": "resend", "tenant": "garam"})
    assert r.status_code == 303
    (sent,) = mail.outbox
    assert sent.to == ["boss@garam.example.test"]
    page = client.get("/ops/tenants/").content.decode()
    assert _alert(page) == ("ok", "boss@garam.example.test 에 초대 메일을 보냈습니다.", False)
    assert _alert(client.get("/ops/tenants/").content.decode()) is None  # 한 번만


def test_invite_kept_even_if_mail_fails(two_tenants: tuple[Seat, Seat]) -> None:
    a, b = two_tenants
    with override_settings(EMAIL_BACKEND=BROKEN_MAIL):
        r = a.client.post(a.url("members/"), {"email": NEW, "role": "staff"})
    assert r.status_code == 303
    assert _failed() == ["accounts.invite"]
    page = a.client.get(a.url("members/")).content.decode()
    assert "초대됨" in page and 'value="resend"' in page
    assert _alert(page) == ("error", f"{NEW} 에 초대 메일을 보내지 못했습니다.", True)
    r = b.client.post(b.url("members/"), {"action": "resend", "email": NEW})
    assert r.status_code == 404 and mail.outbox == []  # 다른 테넌트의 초대는 못 보낸다
    r = a.client.post(a.url("members/"), {"action": "resend", "email": NEW})
    assert r.status_code == 303
    (sent,) = mail.outbox
    assert sent.to == [NEW]
    page = a.client.get(a.url("members/")).content.decode()
    assert _alert(page) == ("ok", f"{NEW} 에 초대 메일을 보냈습니다.", False)
