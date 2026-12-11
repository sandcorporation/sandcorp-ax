"""받은 메일 가르기 표 — 거름 머리마다, 전달 확인 먼저, 고객 답장, 수동 전달."""

from __future__ import annotations

import dataclasses
import hashlib
from typing import Any

import pytest

from mailgate.service import InboundMail
from mailgate.triage import (
    DAILY_LIMIT,
    HOURLY_LIMIT,
    Context,
    Reason,
    Verdict,
    sender_hash,
    triage,
)

INQUIRY = "help@acme.example.com"
STAFF = "kim@acme.example.com"
CUSTOMER = "customer@example.com"
OURS = "<reply-1@out.example.com>"

CTX = Context(inquiry=INQUIRY, staff=frozenset({STAFF}), our_message_ids=frozenset({OURS}))

# 고객이 문의 주소로 보내고, 문의 메일함이 받는 주소로 자동 전달한 메일.
FORWARDED = InboundMail(
    message_id="<m1@example.com>",
    sender=CUSTOMER,
    sender_name="고객",
    to=("acme-ab12cd34@in.example.com",),
    subject="주문 문의",
    date=None,
    text="안녕하세요",
    spf=True,
    dkim=True,
    envelope_from="help+caf_=acme-ab12cd34=in.example.com@acme.example.com",
)
CONFIRMATION = dataclasses.replace(
    FORWARDED,
    sender="forwarding-noreply@google.com",
    subject="(#123456789) 전달 확인",
    envelope_from="forwarding-noreply@google.com",
)


def mail(*headers: tuple[str, str], **changes: Any) -> InboundMail:
    return dataclasses.replace(FORWARDED, headers=headers, **changes)


def ctx(**changes: Any) -> Context:
    return dataclasses.replace(CTX, **changes)


FILTERS: list[tuple[str, InboundMail, Context, Reason]] = [
    ("스팸", mail(spam=True), CTX, Reason.SPAM),
    ("Auto-Submitted", mail(("Auto-Submitted", "auto-replied")), CTX, Reason.AUTO_SUBMITTED),
    ("Precedence bulk", mail(("Precedence", "bulk")), CTX, Reason.PRECEDENCE),
    ("Precedence junk", mail(("precedence", "Junk")), CTX, Reason.PRECEDENCE),
    ("Precedence list", mail(("Precedence", "list")), CTX, Reason.PRECEDENCE),
    ("List-Id", mail(("List-Id", "<news.example.com>")), CTX, Reason.LIST),
    ("mailer-daemon", mail(sender="MAILER-DAEMON@example.com"), CTX, Reason.MAILER_DAEMON),
    ("전달 경로 아님", mail(envelope_from=CUSTOMER), CTX, Reason.NOT_FORWARDED),
    (
        "전달 머리만",
        mail(("X-Forwarded-For", INQUIRY), spf=False, dkim=False),
        CTX,
        Reason.NOT_FORWARDED,
    ),
    ("문의 주소 없음", FORWARDED, ctx(inquiry=""), Reason.NOT_FORWARDED),
    ("하루 상한", FORWARDED, ctx(today=DAILY_LIMIT), Reason.DAILY_LIMIT),
    ("시간당", FORWARDED, ctx(sender_last_hour=HOURLY_LIMIT), Reason.HOURLY_LIMIT),
    ("루프 Message-ID", mail(message_id="reply-1@out.example.com"), CTX, Reason.LOOP),
    ("루프 X-AX-Reply", mail(("X-AX-Reply", "1")), CTX, Reason.LOOP),
    ("꺼짐", FORWARDED, ctx(enabled=False), Reason.OFF),
]


@pytest.mark.parametrize(
    ("m", "c", "reason"), [f[1:] for f in FILTERS], ids=[f[0] for f in FILTERS]
)
def test_filter_table(m: InboundMail, c: Context, reason: Reason) -> None:
    assert triage(m, c) == Verdict("filtered", sender_hash(m.sender), reason)


ACCEPTED: list[tuple[str, InboundMail, Context, str]] = [
    ("보통 문의", FORWARDED, CTX, "inquiry"),
    ("Auto-Submitted: no", mail(("Auto-Submitted", "no")), CTX, "inquiry"),
    ("SPF 만", mail(dkim=False), CTX, "inquiry"),
    (
        "SRS0",
        mail(envelope_from="SRS0=HHH=TT=acme.example.com=help@fwd.example.net"),
        CTX,
        "inquiry",
    ),
    (
        "SRS1",
        mail(envelope_from="SRS1=X=a.example.net==HHH=TT=acme.example.com=help@b.example.net"),
        CTX,
        "inquiry",
    ),
    (
        "전달 머리 + DKIM",
        mail(
            ("X-Forwarded-For", f"{INQUIRY} acme-ab12cd34@in.example.com"),
            envelope_from="bounce@acme.example.com",
            spf=False,
        ),
        CTX,
        "inquiry",
    ),
    (
        "상한 바로 아래",
        FORWARDED,
        ctx(today=DAILY_LIMIT - 1, sender_last_hour=HOURLY_LIMIT - 1),
        "inquiry",
    ),
    (
        "고객 답장",
        mail(
            ("In-Reply-To", OURS),
            ("References", f"<x@example.com> {OURS}"),
            subject="Re: 주문 문의",
        ),
        CTX,
        "inquiry",
    ),
]


@pytest.mark.parametrize(
    ("m", "c", "kind"), [a[1:] for a in ACCEPTED], ids=[a[0] for a in ACCEPTED]
)
def test_accepted(m: InboundMail, c: Context, kind: str) -> None:
    assert triage(m, c) == Verdict(kind, sender_hash(m.sender))  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "m",
    [
        CONFIRMATION,
        dataclasses.replace(
            CONFIRMATION, spam=True, headers=(("Auto-Submitted", "auto-generated"),)
        ),
        dataclasses.replace(CONFIRMATION, headers=(("Precedence", "bulk"), ("List-Id", "x"))),
    ],
    ids=["그대로", "스팸·자동", "대량·리스트"],
)
@pytest.mark.parametrize(
    "c",
    [
        CTX,
        ctx(enabled=False),
        ctx(today=DAILY_LIMIT, sender_last_hour=HOURLY_LIMIT),
        ctx(inquiry=""),
    ],
    ids=["켜짐", "꺼짐", "상한", "문의 주소 없음"],
)
def test_confirmation_before_filters(m: InboundMail, c: Context) -> None:
    assert triage(m, c).kind == "confirmation"


def test_confirmation_needs_authentication() -> None:
    forged = dataclasses.replace(CONFIRMATION, spf=False, dkim=False)
    assert triage(forged, CTX).reason is Reason.NOT_FORWARDED


MANUAL: list[tuple[str, InboundMail, str, Reason | None]] = [
    (
        "등록 직원 Fwd",
        mail(sender=STAFF, subject="Fwd: 주문 문의", envelope_from=STAFF),
        "manual",
        None,
    ),
    (
        "등록 직원 대문자",
        mail(sender="Kim@ACME.example.com", subject="FW: 문의", envelope_from=STAFF),
        "manual",
        None,
    ),
    (
        "문의 주소에서",
        mail(sender=INQUIRY, subject="전달: 문의", envelope_from=INQUIRY),
        "manual",
        None,
    ),
    ("DKIM 만", mail(sender=STAFF, subject="Fwd: 문의", spf=False), "manual", None),
    (
        "미등록 Fwd",
        mail(sender="other@example.com", subject="Fwd: 문의", envelope_from="other@example.com"),
        "filtered",
        Reason.NOT_STAFF,
    ),
    (
        "등록 직원 인증 실패",
        mail(sender=STAFF, subject="Fwd: 문의", spf=False, dkim=False),
        "filtered",
        Reason.NOT_STAFF,
    ),
]


@pytest.mark.parametrize(
    ("m", "kind", "reason"), [x[1:] for x in MANUAL], ids=[x[0] for x in MANUAL]
)
def test_manual_forward(m: InboundMail, kind: str, reason: Reason | None) -> None:
    v = triage(m, CTX)
    assert (v.kind, v.reason) == (kind, reason)


def test_sender_hash_ignores_case_and_brackets() -> None:
    assert sender_hash("<Customer@Example.com>") == sender_hash("customer@example.com")
    assert sender_hash("a@example.com") != sender_hash("b@example.com")


def test_sender_hash_is_keyed_hmac_not_plain_sha256(settings: Any) -> None:
    plain = hashlib.sha256(CUSTOMER.encode()).hexdigest()
    settings.AX_MAIL_SENDER_HASH_KEY = ""
    from_secret = sender_hash(CUSTOMER)  # 키가 비면 SECRET_KEY 에서 파생
    settings.AX_MAIL_SENDER_HASH_KEY = "test-only-sender-hash-key"
    keyed = sender_hash(CUSTOMER)
    assert len({plain, from_secret, keyed}) == 3
    assert keyed == sender_hash("<Customer@Example.com>")


def test_reason_labels() -> None:
    assert Reason.OFF.label == "꺼짐"
    assert {r.label for r in Reason} and all(r.label for r in Reason)
