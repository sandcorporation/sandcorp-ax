"""가짜 메일 서비스: 관리 명령의 서명한 인바운드를 웹훅이 받는다, 보내기·조회·보낸 메일함."""

from __future__ import annotations

from io import StringIO

import pytest
from django.core.management import call_command

from mailgate.models import FakeSent
from mailgate.service import OutgoingMail, service
from mailgate.tests import hooks

pytestmark = pytest.mark.django_db


def _inbound(kind: str) -> str:
    out = StringIO()
    call_command("fake_mail", "inbound", kind, to="acme-ab12cd34@in.example.com", stdout=out)
    return out.getvalue()


def test_command_inbound_is_received_by_webhook() -> None:
    assert _inbound("normal").startswith("200 ")
    [(_, mail, _)] = hooks.CALLS
    assert (mail.sender, mail.to) == ("customer@example.com", ("acme-ab12cd34@in.example.com",))


@pytest.mark.parametrize(
    ("kind", "check"),
    [
        ("fwd", lambda m: m.subject.startswith("Fwd: ")),
        ("auto-reply", lambda m: m.header("auto-submitted") == "auto-replied"),
        ("spam", lambda m: m.spam),
        ("loop", lambda m: m.header("X-AX-Reply") == "1"),
        ("forwarding", lambda m: m.sender == "forwarding-noreply@google.com"),
    ],
)
def test_command_kinds_shape_the_mail(kind: str, check: object) -> None:
    _inbound(kind)
    [(_, mail, _)] = hooks.CALLS
    assert callable(check) and check(mail)


def test_command_replay_and_bad_signature() -> None:
    replay = _inbound("replay").splitlines()
    assert replay == ['200 {"status": "accepted"}', '200 {"status": "replayed"}']
    assert _inbound("bad-signature").startswith("401 ")
    assert len(hooks.CALLS) == 1


def test_send_lookup_and_outbox() -> None:
    svc = service()
    sent = svc.send(
        OutgoingMail(
            from_name="에이크미",
            from_addr="reply@example.com",
            to="customer@example.com",
            subject="Re: 문의",
            text="답장",
            reply_to="help@example.com",
            headers={"In-Reply-To": "<q@example.com>", "X-AX-Reply": "1"},
        )
    )
    assert sent.endswith("@example.com>")
    assert FakeSent.objects.get(message_id=sent).headers["In-Reply-To"] == "<q@example.com>"
    assert (svc.lookup(sent), svc.lookup("<nope@example.com>")) == ("sent", "unknown")
    FakeSent.objects.filter(message_id=sent).update(state=FakeSent.State.FAILED)
    assert svc.lookup(sent) == "failed"
    out = StringIO()
    call_command("fake_mail", "outbox", stdout=out)
    assert sent in out.getvalue() and "Re: 문의" in out.getvalue()
