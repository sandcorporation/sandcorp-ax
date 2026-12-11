"""도우미 본체를 가짜 엑셀 포트로 돌려 실제 서버 끝점(Django 시험 클라이언트)에 붙인다."""

from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from django.conf import settings
from django.test import Client
from sandcorp_kit.auth.clients import disable_client
from sandcorp_kit.auth.outbound import use_network
from sandcorp_kit.auth.testing import FakeIssuer
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.ops import system_principal

from accounts.testing import Seat
from axhelper.excel import FakeExcel, SheetMap
from axhelper.loop import Helper, digest
from axhelper.server import Server, ServerError
from connector import clients, jobs
from connector.models import Job, Snapshot
from connector.testing import HELPER_IDP, bind
from orders import reference

T0 = datetime(2026, 4, 14, 0, 0, tzinfo=UTC)
TOKEN_URL = "https://machines.example.test/token"
_ISS = settings.AX_HELPER_ISSUER
_IDP = HELPER_IDP
CUSTOMERS = SheetMap(tab="거래처", id_col="A", columns={"name": "B", "village": "C"})


@pytest.fixture
def idp() -> Iterator[FakeIssuer]:
    with use_network(_IDP.network), use_clock(FixedClock(T0)):
        yield _IDP


def _transport(idp: FakeIssuer, calls: list[tuple[str, dict[str, str]]]) -> Any:
    web = Client()

    def send(method: str, url: str, body: bytes, headers: dict[str, str]) -> tuple[int, bytes]:
        if url == TOKEN_URL:  # 발급자 흉내 — 자격 이름이 맞으면 토큰
            form = {k: v[0] for k, v in parse_qs(body.decode()).items()}
            cid = form["client_id"]
            token = idp.token(f"client:{cid}", client_id=cid, scope="helper.run")
            return 200, f'{{"access_token": "{token}", "expires_in": 600}}'.encode()
        path = urlsplit(url).path
        calls.append((path, headers))
        r = web.generic(method, path, body, content_type=headers["Content-Type"], headers=headers)
        return r.status_code, r.content

    return send


def _helper(idp: FakeIssuer, client_id: str, excel: FakeExcel, calls: list[Any]) -> Helper:
    server = Server(
        base="https://ax.example.test/helper/",
        token_url=TOKEN_URL,
        client_id=client_id,
        secret="test-only",
        transport=_transport(idp, calls),
    )
    return Helper(server, excel, {"customers": CUSTOMERS})


def _book() -> FakeExcel:
    return FakeExcel(
        {
            "거래처": {
                1: {"A": "id", "B": "거래처", "C": "마을"},
                2: {"A": "C001", "B": "박말순", "C": "솔내읍"},
                3: {"A": "C002", "B": "선우길", "C": "새터"},
                4: {"B": None, "C": ""},  # 빈 줄
            }
        }
    )


def test_read_job_sends_snapshot_then_hash_only(
    two_tenants: tuple[Seat, Seat], idp: FakeIssuer
) -> None:
    a, b = two_tenants
    clients.register(a.tenant, "pc-alpha", principal=system_principal("test", "cli"))
    bind(a.tenant, {"customers": CUSTOMERS})
    calls: list[tuple[str, dict[str, str]]] = []
    helper = _helper(idp, "pc-alpha", _book(), calls)

    helper.send_snapshots()
    helper.send_snapshots()  # 바뀐 게 없다 → 해시만
    assert [p for p, _ in calls] == ["/helper/map", *["/helper/snapshot/customers"] * 2]
    assert calls[1][1]["Content-Encoding"] == "gzip"
    assert calls[1][1]["X-Helper-Version"] == "0.1.0"
    with with_tenant(a.tenant):
        assert [c.name for c in reference.current().customers] == ["박말순", "선우길"]
        snap = Snapshot.objects.get()
        assert snap.digest == digest(_book().read(CUSTOMERS))
        job = jobs.create(Job.Kind.READ)
    with with_tenant(b.tenant):
        assert not Snapshot.objects.exists()
        assert reference.current().customers == ()

    assert helper.tick() == 1
    assert helper.tick() == 0
    with with_tenant(a.tenant):
        job.refresh_from_db()
        assert job.status == "done"
        assert job.result == {"sheets": {"customers": snap.read_at.isoformat()}}


def test_unknown_job_fails_and_disabled_credential_stops(
    two_tenants: tuple[Seat, Seat], idp: FakeIssuer
) -> None:
    a, _ = two_tenants
    clients.register(a.tenant, "pc-alpha", principal=system_principal("test", "cli"))
    helper = _helper(idp, "pc-alpha", _book(), [])
    with with_tenant(a.tenant):
        job = Job.objects.create(kind="mystery", payload={})
    assert helper.tick() == 1
    with with_tenant(a.tenant):
        job.refresh_from_db()
        assert job.status == "failed"

    disable_client(_ISS, "pc-alpha", principal=system_principal("test", "cli"))
    with pytest.raises(ServerError) as e:
        helper.tick()
    assert e.value.status == 401
