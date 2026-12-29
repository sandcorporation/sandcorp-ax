"""메일 받기 → 건(#90): 시나리오 3·4·5·10·11·12 를 가짜 어댑터 인바운드로, 테넌트 격리, 같은 메일
두 번째 200·건 하나, 웹훅 응답이 AI 를 기다리지 않음."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from django.test import Client, RequestFactory
from sandcorp_kit.ai.llm import JSON, LlmResponse, Usage
from sandcorp_kit.ai.models import AiRun
from sandcorp_kit.ai.providers import FakeProvider
from sandcorp_kit.ai.slots import llm_provider
from sandcorp_kit.ai.usage import MONTHLY_COST_RULE
from sandcorp_kit.core import worker
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Outbox
from sandcorp_kit.core.tenancy import session_principal
from sandcorp_kit.perm.effective import with_scopes
from sandcorp_kit.usage.limits import set_limit

from accounts.notices import NOTICE_KEY
from accounts.testing import Seat
from intake import ai as intake_ai
from intake import mail_settings
from intake.models import FlowDef, FlowSettings, LedgerEntry, MailHead, Message, Paste
from intake.views import REPLY_QUEUED
from mailgate import inbound
from mailgate.fake import inbound_body, sign
from mailgate.models import FilteredMail, ForwardingConfirmation, InboundAddress
from mailgate.triage import Reason, sender_hash

T0 = datetime(2026, 12, 10, 1, 0, tzinfo=UTC)
SECRET = "test-only-mail-webhook-secret"
KEY = "quote_mail"
FIELDS = [
    {"id": "f1", "name": "고객 이름", "type": "short"},
    {"id": "f2", "name": "고객 메일", "type": "short"},
    {"id": "f3", "name": "분류", "type": "list", "values": ["견적", "배송"]},
    {"id": "f4", "name": "답장 초안", "type": "long"},
]
CUSTOMER = "customer@example.com"


def _inquiry(who: Seat) -> str:
    return f"help@{who.tenant.slug}.example.com"


def _staff(who: Seat) -> str:
    return f"staff@{who.tenant.slug}.example.com"


@pytest.fixture
def desk(two_tenants: tuple[Seat, Seat]) -> tuple[Seat, Seat]:
    """두 테넌트에 같은 키의 메일 업무 — 켜짐, 문의·직원 주소 등록, 받는 주소 발급."""
    for who in two_tenants:
        with with_tenant(who.tenant):
            FlowDef.objects.create(
                key=KEY, name="견적 문의", source="mail", target="mail_reply", fields=FIELDS
            )
            FlowSettings.objects.create(
                flow=KEY, inquiry_address=_inquiry(who), staff_addresses=[_staff(who)]
            )
            inbound.issue(KEY)
    return two_tenants


def _to(who: Seat) -> str:
    with with_tenant(who.tenant):
        found = inbound.active(KEY)
        assert found is not None
        return found.address


def _mail(who: Seat, kind: str = "normal", **mail: Any) -> dict[str, Any]:
    """`who` 의 받는 주소로 오는 웹훅 본문(객체). 보통 문의는 문의 메일함이 자동 전달한 꼴."""
    sender = mail.pop("sender", CUSTOMER)
    via = mail.pop("via", _inquiry(who) if kind == "normal" else "")
    body = inbound_body(
        kind,
        to=_to(who),
        sender=sender,
        subject=mail.pop("subject", "견적 문의드립니다"),
        text=mail.pop("text", "상토 20포 견적 부탁드립니다."),
        at=T0,
        via=via,
        in_reply_to=mail.pop("in_reply_to", ""),
    )
    data: dict[str, Any] = json.loads(body)
    data["mail"].update(mail)
    return data


def _post(data: dict[str, Any], *, secret: str = SECRET) -> int:
    body = json.dumps(data, ensure_ascii=False).encode()
    with use_clock(FixedClock(T0)):
        return (
            Client()
            .post(
                "/hooks/mail/",
                body,
                content_type="application/json",
                headers=sign(secret, body, T0),
            )
            .status_code
        )


def _again(data: dict[str, Any]) -> dict[str, Any]:
    """같은 메일을 새 이벤트 id 로 — 서비스가 다시 보낸 것."""
    return {**data, "event_id": data["event_id"] + "-again"}


def _cases(who: Seat) -> list[Message]:
    with with_tenant(who.tenant):
        return list(Message.objects.select_related("paste").order_by("paste__pasted_at", "pk"))


def _filtered(who: Seat) -> list[str]:
    with with_tenant(who.tenant):
        return sorted(FilteredMail.objects.values_list("reason", flat=True))


def test_scenario_4_inquiry_becomes_case_without_waiting_for_ai(
    desk: tuple[Seat, Seat],
) -> None:
    a, _ = desk
    assert _post(_mail(a, from_name="김고객")) == 200
    [m] = _cases(a)
    assert (m.paste.source, m.paste.pasted_by_id, m.paste.flow) == ("mail", None, KEY)
    assert m.text == "견적 문의드립니다\n\n상토 20포 견적 부탁드립니다."
    assert {k: m.draft[k] for k in ("sender", "subject", "f1", "f2", "f3", "f4")} == {
        "sender": "김고객",
        "subject": "견적 문의드립니다",
        "f1": "김고객",
        "f2": CUSTOMER,
        "f3": "",
        "f4": "",
    }
    with with_tenant(a.tenant):
        head = MailHead.objects.get()
        (pasted,) = LedgerEntry.objects.filter(action=LedgerEntry.Action.PASTED)
        jobs = list(Outbox.objects.filter(topic=intake_ai.TOPIC).values_list("status", flat=True))
        runs = AiRun.objects.count()
    assert (head.sender, head.manual, pasted.actor_id) == (CUSTOMER, False, None)
    assert head.sender_hash == sender_hash(CUSTOMER)  # 걸러낸 줄(`FilteredMail`)과 같은 함수
    # 응답 전에 AI 를 부르지 않았다 — 워커 일감만 남았다.
    assert (jobs, runs) == ([Outbox.Status.PENDING], 0)
    with use_clock(FixedClock(T0)):  # 「오늘」은 받은 날
        page = a.client.get(a.url(f"w/{KEY}/")).content.decode()
    assert "견적 문의드립니다" in page and CUSTOMER in page and "받은 메일" in page
    # 메일 묶음은 「메일 받음」, 목록 줄 요약은 메일 제목(#129)
    assert "메일 받음 · 1건" in page and "붙여넣음 · " not in page
    assert '<span class="ax-row-sum">견적 문의드립니다</span>' in page
    assert '붙여넣은 묶음 <span class="ax-mono">0</span>개' in page
    assert '오늘 받은 메일 <span class="ax-mono">1</span>통' in page


def test_ai_runs_later_as_system_with_tenant_cost(desk: tuple[Seat, Seat]) -> None:
    a, _ = desk
    assert _post(_mail(a)) == 200
    answer: dict[str, JSON] = {"f3": "견적", "f4": "견적서를 보내 드리겠습니다."}
    fake = FakeProvider().script(
        LlmResponse(
            text=json.dumps(answer), usage=Usage(input=40, output=10), model="m", json=answer
        )
    )
    with llm_provider.override({"fake": fake}):
        worker.run_once("test")
    [m] = _cases(a)
    assert m.ai == answer
    with with_tenant(a.tenant):
        (entry,) = LedgerEntry.objects.filter(action=LedgerEntry.Action.AI_SUGGESTED)
        run = AiRun.objects.get()  # 문맥 테넌트의 비용
    assert (entry.actor_id, run.principal_kind) == (None, "system")


def test_scenario_12_ai_off_or_over_limit_leaves_blank_case(desk: tuple[Seat, Seat]) -> None:
    a, b = desk
    with with_tenant(a.tenant):
        FlowSettings.objects.update(ai_enabled=False)
    with with_tenant(b.tenant):
        request = RequestFactory().get(b.url())
        request.user = b.user
        found = session_principal(request)
        assert found is not None
        set_limit(with_scopes(found), MONTHLY_COST_RULE, limit=100, reason="시험: 작은 한도")
    assert _post(_mail(a)) == 200
    assert _post(_mail(b)) == 200
    fake = FakeProvider()
    with llm_provider.override({"fake": fake}):
        worker.run_once("test")
    assert fake.requests == []
    [ma], [mb] = _cases(a), _cases(b)
    assert (ma.ai, mb.ai, ma.draft["f3"], mb.draft["f4"]) == ({}, {}, "", "")
    with with_tenant(b.tenant):
        assert LedgerEntry.objects.filter(action=LedgerEntry.Action.AI_LIMITED).count() == 1


def test_same_mail_twice_is_200_and_one_case(desk: tuple[Seat, Seat]) -> None:
    a, _ = desk
    first = _mail(a)
    assert (_post(first), _post(_again(first))) == (200, 200)
    no_id = _mail(a, message_id="", subject="아이디 없는 메일")
    assert (_post(no_id), _post(_again(no_id))) == (200, 200)
    assert len(_cases(a)) == 2
    assert _filtered(a) == []


def test_mail_reaches_only_the_tenant_of_its_address(desk: tuple[Seat, Seat]) -> None:
    a, b = desk
    assert _post(_mail(b, via=_inquiry(b))) == 200
    assert (len(_cases(a)), len(_cases(b))) == (0, 1)
    # 다른 테넌트 문의 주소로 전달된 메일은 전달 경로가 아니다.
    assert _post(_mail(a, via=_inquiry(b), subject="엇갈린 전달")) == 200
    assert (len(_cases(a)), _filtered(a)) == (0, [Reason.NOT_FORWARDED])
    page = a.client.get(a.url(f"w/{KEY}/")).content.decode()
    assert "견적 문의드립니다" not in page


def test_unknown_address_is_dropped(desk: tuple[Seat, Seat]) -> None:
    a, b = desk
    data = _mail(a)
    data["mail"]["to"] = ["nobody@in.example.test"]
    assert _post(data) == 200
    assert (_cases(a), _cases(b), _filtered(a), _filtered(b)) == ([], [], [], [])


def test_scenario_3_forwarding_confirmation_in_settings_no_case(desk: tuple[Seat, Seat]) -> None:
    a, _ = desk
    with with_tenant(a.tenant):
        FlowSettings.objects.update(enabled=False)  # 켜기 전에 전달을 설정한다
    assert _post(_mail(a, "forwarding")) == 200
    assert (_cases(a), _filtered(a)) == ([], [])
    page = a.client.get(a.url("settings/flow/")).content.decode()
    assert "123456789" in page
    assert 'href="https://mail-settings.example.com/confirm?code=123456789"' in page
    # 허용 도메인이 아닌 링크는 글로만.
    other = _mail(a, "forwarding")
    other["mail"] |= {"subject": "전달 확인", "text": "코드 987654321 https://evil.example.net/x"}
    assert _post(other) == 200
    with with_tenant(a.tenant):
        last = ForwardingConfirmation.objects.first()
    assert last is not None and (last.code, last.linked) == ("987654321", False)
    page = a.client.get(a.url("settings/flow/")).content.decode()
    assert "https://evil.example.net/x" in page and 'href="https://evil.example.net' not in page


def test_forwarded_case_counts_as_forward_arrival(desk: tuple[Seat, Seat]) -> None:
    """건이 된 전달 메일은 「전달이 걸렸다」의 증거다(#190)."""
    a, _ = desk
    with with_tenant(a.tenant):
        InboundAddress.objects.update(issued_at=T0 - timedelta(hours=1))  # 메일(T0)보다 먼저 발급
        assert mail_settings.last_forward(KEY, inbound.active(KEY)) is None
    assert _post(_mail(a)) == 200
    with with_tenant(a.tenant):
        assert mail_settings.last_forward(KEY, inbound.active(KEY)) is not None


def test_scenario_5_manual_forward_by_staff_only(desk: tuple[Seat, Seat]) -> None:
    a, _ = desk
    assert _post(_mail(a, "fwd", sender=_staff(a), from_name="직원")) == 200
    [m] = _cases(a)
    assert (m.draft["f1"], m.draft["f2"], m.draft["subject"]) == ("", "", "Fwd: 견적 문의드립니다")
    with with_tenant(a.tenant):
        assert MailHead.objects.get().manual is True
    # 미등록 주소의 Fwd: · 등록 직원이라도 인증 실패면 거름.
    assert _post(_mail(a, "fwd", sender="stranger@example.com")) == 200
    assert _post(_mail(a, "fwd", sender=_staff(a), spf="fail", dkim="fail", subject="다른")) == 200
    assert len(_cases(a)) == 1
    assert _filtered(a) == [Reason.NOT_STAFF, Reason.NOT_STAFF]


def test_staff_forward_confirm_names_customer_not_staff(desk: tuple[Seat, Seat]) -> None:
    """직원 전달 건은 알림·건 제목이 고칠 때 넣은 고객 메일이다(#201). 보통 문의는 그대로."""
    a, _ = desk
    with with_tenant(a.tenant):
        FlowSettings.objects.filter(flow=KEY).update(enabled=True)
    assert _post(_mail(a, "fwd", sender=_staff(a))) == 200
    assert _post(_mail(a, from_name="김고객", subject="배송 문의")) == 200
    fwd, plain = sorted(_cases(a), key=lambda m: not m.draft.get("manual"))
    for m, mail in ((fwd, "real@example.com"), (plain, CUSTOMER)):
        form = {"action": "confirm", "f1": "홍고객", "f2": mail, "f3": "견적", "f4": "네"}
        assert a.client.post(a.url(f"m/{m.pk}/"), form).status_code == 303
        text = a.client.session[NOTICE_KEY]["text"]
        who = "real@example.com" if m == fwd else "김고객"
        assert text == f"1번 {who} {REPLY_QUEUED}"
    assert _staff(a) not in a.client.get(a.url(f"w/{KEY}/")).content.decode()


def test_scenario_10_auto_spam_loop_off_filtered_bad_signature_401(
    desk: tuple[Seat, Seat],
) -> None:
    a, _ = desk
    for kind in ("auto-reply", "spam", "loop"):
        assert _post(_mail(a, kind, via=_inquiry(a))) == 200
    assert _post(_mail(a), secret="not-the-secret") == 401
    with with_tenant(a.tenant):
        FlowSettings.objects.update(enabled=False)
    assert _post(_mail(a, subject="꺼진 뒤")) == 200
    assert _cases(a) == []
    assert _filtered(a) == sorted([Reason.AUTO_SUBMITTED, Reason.SPAM, Reason.LOOP, Reason.OFF])
    with use_clock(FixedClock(T0)):  # 걸러낸 줄은 7일만 보인다
        page = a.client.get(a.url("settings/flow/")).content.decode()
    assert "걸러낸 메일 4" in page


def test_scenario_11_customer_reply_links_previous_case(desk: tuple[Seat, Seat]) -> None:
    a, _ = desk
    first = _mail(a, message_id="<first@example.com>")
    assert _post(first) == 200
    reply = _mail(a, subject="Re: 견적 문의드립니다", in_reply_to="<first@example.com>")
    assert _post(reply) == 200
    with with_tenant(a.tenant):
        head = MailHead.objects.exclude(message_id="first@example.com").get()
        before = Message.objects.get(paste__mail__message_id="first@example.com")
        after = Message.objects.get(paste=head.paste_id)
    assert head.previous is not None and head.previous.paste_id == before.paste_id
    page = a.client.get(a.url(f"w/{KEY}/") + f"?m={after.pk}").content.decode()
    assert f"?m={before.pk}" in page and "앞서 받은 문의 건 보기" in page


def test_retired_address_still_filtered_by_real_hook(desk: tuple[Seat, Seat]) -> None:
    a, _ = desk
    old = _mail(a)
    with with_tenant(a.tenant):
        inbound.reissue(KEY)
    assert _post(old) == 200
    assert (_cases(a), _filtered(a)) == ([], [Reason.RETIRED])
    with with_tenant(a.tenant):
        assert not Paste.objects.exists()
