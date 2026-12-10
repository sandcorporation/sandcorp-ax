"""시험용 가짜 메일 연결 경계(`mailbox_link.use(FakeMailbox())`). 연결은 테넌트 slug 마다 따로."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import UTC, datetime

from django.http import HttpRequest
from sandcorp_kit.core.context import current_tenant

from intake.mailbox_link import Connection, Folder, Outcome, Provider

AT = datetime(2026, 12, 10, 1, 20, tzinfo=UTC)
FOLDERS = [Folder("f-inbox", "받은 편지함"), Folder("f-ask", "받은 편지함/문의"),
           Folder("f-order", "받은 편지함/주문")]  # fmt: skip


def outlook(cid: str = "c1", address: str = "help@hanbit.example.com", **kw: object) -> Connection:
    base = Connection(cid, "microsoft", address, "connected", True, "정하윤", True, AT, AT)
    return replace(base, **kw)  # type: ignore[arg-type]


def gmail(cid: str = "g1", address: str = "cs@hanbit.example.com", **kw: object) -> Connection:
    base = Connection(cid, "google", address, "connected", False, "정하윤", True, AT)
    return replace(base, **kw)  # type: ignore[arg-type]


@dataclass
class FakeMailbox:
    by_tenant: dict[str, list[Connection]] = field(default_factory=dict)
    next: Outcome | None = None  # 다음 화면이 읽을 돌아온 결과
    started: list[dict[str, object]] = field(default_factory=list)
    disconnected: list[str] = field(default_factory=list)

    def add(self, slug: str, *conns: Connection) -> None:
        self.by_tenant.setdefault(slug, []).extend(conns)

    def connections(self) -> list[Connection]:
        return list(self.by_tenant.get(current_tenant().slug, []))

    def folders(self, connection_id: str) -> list[Folder]:
        return list(FOLDERS)

    def start(
        self,
        request: HttpRequest,
        provider: Provider,
        *,
        back: str,
        connection_id: str = "",
        read: bool = False,
    ) -> str:
        self.started.append({"provider": provider, "back": back, "id": connection_id, "read": read})
        return f"https://login.example.test/authorize?p={provider}"

    def outcome(self, request: HttpRequest) -> Outcome | None:
        got, self.next = self.next, None
        return got

    def disconnect(self, connection_id: str) -> None:
        slug = current_tenant().slug
        self.by_tenant[slug] = [c for c in self.by_tenant.get(slug, []) if c.id != connection_id]
        self.disconnected.append(connection_id)
