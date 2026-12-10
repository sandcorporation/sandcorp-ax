"""시험용 키트 메일함 — 가짜 공급자(`FakeProviders`)를 `use_network` 로 꽂고, 앱 화면에서
공급자 허락 화면 → 키트 콜백 → 앱 돌아오는 길(`/mailbox/back/`)까지 잇는다."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit

from django.conf import settings
from sandcorp_kit.core.clock import FixedClock, clock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.mailbox.models import MailConnection
from sandcorp_kit.mailbox.outbound import use_network
from sandcorp_kit.mailbox.testing import Account, FakeProviders

from accounts.testing import Seat

RECORDED = Path(settings.BASE_DIR) / "tests" / "spec_vectors" / "mailbox" / "recorded"
HELP = Account("87d349ed-44d7-43e1-9a83-5f2406dee5bd", "help@hanbit.example.com")
SALES = Account("5e1c0a52-0000-4000-8000-000000000002", "sales@hanbit.example.com")
CS = Account("110169484474386276334", "cs@hanbit.example.com")  # Google(`sub`·`email`)
PAGE = "settings/mailbox/"
FLOW = "settings/flow/"
CALLBACK = "/kit/mailbox/oauth/callback/"
INBOX, ASK, SENT = "AAMk-inbox", "AAMk-ask", "AAMk-sent"


@contextmanager
def providers() -> Iterator[FakeProviders]:
    fakes = FakeProviders(RECORDED, {"help": HELP, "sales": SALES, "cs": CS})
    with use_clock(FixedClock()), use_network(fakes.network):
        fakes.put_folder("help", INBOX, "Inbox")
        fakes.put_folder("help", ASK, "문의")
        fakes.put_folder("help", SENT, "Sent Items")
        yield fakes


def returned(who: Seat, query: dict[str, str]) -> str:
    """키트 콜백 → 앱 돌아오는 길 → 결과를 그린 앱 화면 본문."""
    r = who.client.get(CALLBACK, query)
    assert r.status_code == 302, r.content
    back = urlsplit(r["Location"])
    r = who.client.get(f"{back.path}?{back.query}")
    assert r.status_code == 303
    return who.client.get(r["Location"]).content.decode()


def go(
    who: Seat, fakes: FakeProviders, post: dict[str, str], *, path: str = PAGE,
    account: str = "help", **choice: object,
) -> str:  # fmt: skip
    """앱 화면 POST(연결·다시 연결·받기 권한) → 가짜 허락 화면에서 고르기 → 결과 화면."""
    r = who.client.post(who.url(path), post)
    assert r.status_code == 303, r.content
    return returned(who, fakes.authorize(r["Location"], account=account, **choice))  # type: ignore[arg-type]


def connect(who: Seat, fakes: FakeProviders, provider: str = "microsoft", **kw: object) -> str:
    return go(who, fakes, {"action": "connect", "provider": provider}, **kw)  # type: ignore[arg-type]


def line(who: Seat, address: str = HELP.mail) -> MailConnection:
    with with_tenant(who.tenant):
        return MailConnection.objects.exclude(status="disconnected").get(address=address)


def with_read(who: Seat, fakes: FakeProviders, address: str = HELP.mail, **choice: object) -> str:
    """Outlook 연결에 받기 범위를 더한다(연결 카드 [받기 권한 더하기])."""
    return go(who, fakes, {"action": "read", "id": line(who, address).pk}, **choice)  # type: ignore[arg-type]


def stored(who: Seat, address: str, provider: str = "microsoft", **row: object) -> MailConnection:
    """허락 화면을 거치지 않고 키트 줄을 바로 둔다(화면만 보는 e2e 용, 토큰 없음)."""
    with with_tenant(who.tenant):
        return MailConnection.objects.create(
            provider=provider, address=address, account_id=f"acct-{address}",
            scopes=["Mail.Send"] if provider == "microsoft" else ["gmail.send"],
            connected_by=str(who.user.pk), connected_at=clock().now(), **row,
        )  # fmt: skip
