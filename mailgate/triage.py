"""받은 메일 가르기 — 전달 확인 / 거름(이유) / 수동 전달 / 보통 문의 (명세 #84 「거름」).

DB·네트워크 없는 순수 함수다. 테넌트 문맥(`Context`)은 부르는 쪽이 모아 넘긴다. 순서:
전달 확인 → 꺼짐 → 루프 → 스팸·자동 메일 머리 → 받는 길(수동 전달·전달 경로) → 하루·시간당 상한.

연결 메일함(`Context.route == "mailbox"`, 명세 #101 「거름」)은 전달 확인·전달 경로 검증을 건너뛰고,
루프에 From = 연결 주소(`Context.own`)를 더한다.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum
from typing import Literal

from django.conf import settings
from django.utils.crypto import salted_hmac

from mailgate.service import InboundMail

type Kind = Literal["confirmation", "filtered", "manual", "inquiry"]

HASH_SALT = "mailgate.triage.sender_hash"
FORWARDING_SENDERS = frozenset({"forwarding-noreply@google.com"})
"""전달 확인 메일을 보내는 알려진 주소."""

DAILY_LIMIT = 500
HOURLY_LIMIT = 20

FORWARD_HEADERS = frozenset(
    {"x-forwarded-for", "x-forwarded-to", "x-original-to", "delivered-to", "resent-from"}
)
_FWD_SUBJECT = re.compile(r"^\s*(fwd?|전달)\s*:", re.IGNORECASE)
_ADDRESS = re.compile(r"[^\s<>,;:\"']+@[^\s<>,;:\"']+")


class Reason(StrEnum):
    OFF = "off"
    LOOP = "loop"
    SPAM = "spam"
    AUTO_SUBMITTED = "auto_submitted"
    PRECEDENCE = "precedence"
    LIST = "list"
    MAILER_DAEMON = "mailer_daemon"
    NOT_STAFF = "not_staff"
    NOT_FORWARDED = "not_forwarded"
    DAILY_LIMIT = "daily_limit"
    HOURLY_LIMIT = "hourly_limit"
    RETIRED = "retired"  # 다시 발급으로 무효가 된 받는 주소(받는 주소 단계, triage 밖)
    ROUTE_CHANGED = "route_changed"  # 받기를 메일함으로 바꾼 뒤 옛 주소로 온 메일(triage 밖)

    @property
    def label(self) -> str:
        return _LABELS[self]


_LABELS = {
    Reason.OFF: "꺼짐",
    Reason.LOOP: "되돌아온 우리 메일",
    Reason.SPAM: "스팸",
    Reason.AUTO_SUBMITTED: "자동 메일",
    Reason.PRECEDENCE: "대량 메일",
    Reason.LIST: "메일링 리스트",
    Reason.MAILER_DAEMON: "반송 알림",
    Reason.NOT_STAFF: "수동 전달 거부",
    Reason.NOT_FORWARDED: "전달 경로 아님",
    Reason.DAILY_LIMIT: "하루 상한",
    Reason.HOURLY_LIMIT: "시간당 상한",
    Reason.RETIRED: "무효가 된 받는 주소",
    Reason.ROUTE_CHANGED: "받는 곳 바뀜",
}


@dataclass(frozen=True, slots=True)
class Context:
    """테넌트×업무 문맥.

    `today`·`sender_last_hour` 는 이 메일 앞까지 받아들인 수다(테넌트 오늘, 같은 보낸 이 1시간).
    """

    inquiry: str
    staff: frozenset[str] = frozenset()
    today: int = 0
    sender_last_hour: int = 0
    our_message_ids: frozenset[str] = frozenset()
    enabled: bool = True
    route: str = "forward"  # `mailgate.service.InletKind`
    own: str = ""  # 연결 메일함 주소 — 이 주소가 보낸 메일은 루프


@dataclass(frozen=True, slots=True)
class Verdict:
    kind: Kind
    sender_hash: str
    reason: Reason | None = None


def address(value: str) -> str:
    """비교용 주소 — 앞뒤 공백·꺾쇠를 떼고 소문자."""
    return value.strip().strip("<>").strip().lower()


def sender_hash(sender: str) -> str:
    """보낸 이 해시 — 걸러낸 줄·시간당 수 세기에 쓴다. 키 있는 HMAC(소문자 주소)이라 주소 목록을
    돌려 대조해도 키 없이는 되찾지 못한다. 키는 `AX_MAIL_SENDER_HASH_KEY`, 비면 `SECRET_KEY`."""
    key = settings.AX_MAIL_SENDER_HASH_KEY or settings.SECRET_KEY
    return salted_hmac(HASH_SALT, address(sender), secret=key, algorithm="sha256").hexdigest()


def _message_id(value: str) -> str:
    return value.strip().strip("<>").strip()


def _envelope_candidates(envelope: str) -> set[str]:
    """envelope 발신자가 가리키는 원래 주소들 — 그대로, SRS0/SRS1 풀기, `+` 부주소 떼기."""
    env = address(envelope)
    local, _, domain = env.rpartition("@")
    if not local:
        return set()
    found = {env, f"{local.split('+', 1)[0]}@{domain}"}
    srs = local
    if srs.startswith("srs1="):
        _, _, rest = srs.partition("==")
        srs = f"srs0={rest}" if rest else ""
    if srs.startswith("srs0="):
        parts = srs.split("=", 4)
        if len(parts) == 5:
            found.add(f"{parts[4]}@{parts[3]}")
    return found


def _forwarded(mail: InboundMail, inquiry: str) -> bool:
    """전달 경로: SPF 또는 DKIM 통과, 그리고 envelope 발신자나 전달 머리에 등록 문의 주소."""
    if not inquiry or not (mail.spf or mail.dkim):
        return False
    if inquiry in _envelope_candidates(mail.envelope_from):
        return True
    return any(
        inquiry in {address(a) for a in _ADDRESS.findall(v)}
        for k, v in mail.headers
        if k.lower() in FORWARD_HEADERS
    )


def _header_reason(mail: InboundMail) -> Reason | None:
    if mail.spam:
        return Reason.SPAM
    auto = mail.header("Auto-Submitted").split(";", 1)[0].strip().lower()
    if auto and auto != "no":
        return Reason.AUTO_SUBMITTED
    if mail.header("Precedence").strip().lower() in {"bulk", "junk", "list"}:
        return Reason.PRECEDENCE
    if mail.header("List-Id").strip():
        return Reason.LIST
    if address(mail.sender).partition("@")[0] == "mailer-daemon":
        return Reason.MAILER_DAEMON
    return None


def triage(mail: InboundMail, ctx: Context) -> Verdict:
    """받은 메일 한 통을 가른다. 고객 답장의 `In-Reply-To`·`References` 는 보지 않는다."""
    sender = address(mail.sender)
    digest = sender_hash(sender)

    def filtered(reason: Reason) -> Verdict:
        return Verdict("filtered", digest, reason)

    mailbox = ctx.route == "mailbox"
    if not mailbox and sender in FORWARDING_SENDERS and (mail.spf or mail.dkim):
        return Verdict("confirmation", digest)
    if not ctx.enabled:
        return filtered(Reason.OFF)
    ours = {_message_id(m) for m in ctx.our_message_ids}
    if _message_id(mail.message_id) in ours or mail.header("X-AX-Reply"):
        return filtered(Reason.LOOP)
    if mailbox and ctx.own and sender == address(ctx.own):
        return filtered(Reason.LOOP)
    if (reason := _header_reason(mail)) is not None:
        return filtered(reason)

    inquiry = address(ctx.inquiry)
    registered = {address(a) for a in ctx.staff} | ({inquiry} if inquiry else set())
    kind: Kind
    if mailbox:  # 공급자가 이미 받은 메일함 — 전달 경로·수동 전달 서명 검증이 없다
        kind = "manual" if sender in registered else "inquiry"
    elif sender in registered:
        if not (mail.spf or mail.dkim):
            return filtered(Reason.NOT_STAFF)
        kind = "manual"
    elif _forwarded(mail, inquiry):
        kind = "inquiry"
    elif _FWD_SUBJECT.match(mail.subject):
        return filtered(Reason.NOT_STAFF)
    else:
        return filtered(Reason.NOT_FORWARDED)

    if ctx.today >= DAILY_LIMIT:
        return filtered(Reason.DAILY_LIMIT)
    if ctx.sender_last_hour >= HOURLY_LIMIT:
        return filtered(Reason.HOURLY_LIMIT)
    return Verdict(kind, digest)
