"""메일함 연결의 얇은 경계 — kit Slot `mailbox.provider` 자리. 화면은 이것만 부른다.

실제 연결(kit `kit_mailbox` 의 연결 줄·OAuth·폴더 목록·끊기)은 kit mailbox 판이 나오면
#104 가 채운다.
그 전에는 `NotAvailable` — 연결 없음, 연결을 시작할 수 없음. 시험은 `use()` 로 가짜를 꽂는다.
모든 함수는 지금 테넌트 문맥에서 부른다 — 다른 테넌트의 연결은 보이지 않는다.
이름(공급자 `google`·`microsoft`, 상태, 실패 이유)은 kit mailbox 명세의 것을 그대로 쓴다.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Protocol

from django.http import HttpRequest

type Provider = Literal["google", "microsoft"]
type State = Literal["connected", "needs_reconnect", "disconnected"]
type Failure = Literal[
    "cancelled",
    "state_mismatch",
    "scope_missing",
    "account_taken",
    "provider_error",
    "admin_consent_required",
    "already_connected",
    "account_mismatch",  # 다시 연결·범위 늘리기를 다른 계정으로 허락
]
type Done = Literal["connected", "reconnected", "read_added", "failed"]

PROVIDER_LABELS: dict[Provider, str] = {"microsoft": "Outlook", "google": "Gmail"}


@dataclass(frozen=True)
class Folder:
    id: str
    name: str


@dataclass(frozen=True)
class Connection:
    id: str
    provider: Provider
    address: str
    state: State
    can_read: bool  # 받기 범위(`Mail.Read`)를 허락받았나 — Outlook 만
    by: str  # 연결한 사람
    by_active: bool  # 연결한 사람이 아직 활성 멤버인가(퇴사면 경고만)
    at: datetime | None = None  # 연결한 때
    last_received: datetime | None = None
    reason: str = ""  # needs_reconnect 이유 코드(`REASONS`)
    since: datetime | None = None  # needs_reconnect 가 된 때
    gap_days: int = 0  # 마지막 다시 연결 전 끊겨 있던 날 수

    @property
    def label(self) -> str:
        return PROVIDER_LABELS[self.provider]


@dataclass(frozen=True)
class Outcome:
    """공급자 허락 화면에서 돌아온 결과."""

    done: Done
    address: str = ""
    failure: Failure | None = None
    consent_url: str = ""  # admin_consent_required 일 때 관리자 동의 주소


class MailboxProvider(Protocol):
    def connections(self) -> list[Connection]:
        """지금 테넌트의 끊지 않은 연결."""
        ...

    def folders(self, connection_id: str) -> list[Folder]:
        """받을 폴더 후보. 보낸·임시·정크·지운 편지함은 뺀다."""
        ...

    def start(
        self,
        request: HttpRequest,
        provider: Provider,
        *,
        back: str,
        connection_id: str = "",
        read: bool = False,
    ) -> str:
        """허락 화면 주소. `connection_id` 면 그 연결의 다시 연결(`read` 면 받기 범위 더하기).
        끝나면 `back` 으로 돌아온다. 쓸 수 없으면 빈 문자열."""
        ...

    def outcome(self, request: HttpRequest) -> Outcome | None:
        """돌아온 결과(한 번만 읽힌다). 없으면 None."""
        ...

    def disconnect(self, connection_id: str) -> None:
        """토큰을 무르고 지운다. 상태는 disconnected."""
        ...


class NotAvailable:
    def connections(self) -> list[Connection]:
        return []

    def folders(self, connection_id: str) -> list[Folder]:
        return []

    def start(
        self,
        request: HttpRequest,
        provider: Provider,
        *,
        back: str,
        connection_id: str = "",
        read: bool = False,
    ) -> str:
        return ""

    def outcome(self, request: HttpRequest) -> Outcome | None:
        return None

    def disconnect(self, connection_id: str) -> None:
        return None


_provider: MailboxProvider = NotAvailable()


def provider() -> MailboxProvider:
    return _provider


def use(new: MailboxProvider) -> MailboxProvider:
    """경계를 바꿔 끼우고 앞의 것을 돌려준다(#104 의 kit 연결·시험의 가짜)."""
    global _provider
    old, _provider = _provider, new
    return old


def find(connection_id: str) -> Connection | None:
    """지금 테넌트의 그 연결. 없거나 다른 테넌트 것이면 None."""
    return next((c for c in provider().connections() if c.id == connection_id), None)
