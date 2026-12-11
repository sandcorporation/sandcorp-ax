"""연결 도우미 끝점: 기계 자격 하나 = 테넌트 하나, 일감 집기·결과 보고, 사본 받기, 격리."""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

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
from connector import clients, jobs, snapshots
from connector.models import Job, SnapshotRow
from connector.testing import HELPER_IDP, bind_all
from orders import reference

T0 = datetime(2026, 4, 14, 0, 0, tzinfo=UTC)
CUSTOMERS = [
    {"row": 2, "id": "C001", "values": {"name": "박말순", "village": "솔내읍"}},
    {"row": 3, "id": "C002", "values": {"name": "선우길", "village": "새터"}},
    {"row": 4, "id": "C002", "values": {"name": "선우길(복사)", "village": "새터"}},
    {"row": 5, "id": "", "values": {"name": "손으로 쓴 줄"}},
]


_ISS = settings.AX_HELPER_ISSUER
_IDP = HELPER_IDP


@pytest.fixture
def idp() -> Iterator[FakeIssuer]:
    with use_network(_IDP.network):
        yield _IDP


def _register(seat: Seat, client_id: str) -> None:
    clients.register(seat.tenant, client_id, principal=system_principal("test", "cli"))


def _helper(idp: FakeIssuer, client_id: str) -> Client:
    token = idp.token(f"client:{client_id}", client_id=client_id, scope="helper.run")
    return Client(HTTP_AUTHORIZATION=f"Bearer {token}", HTTP_X_HELPER_VERSION="0.1.0")


def _post(c: Client, path: str, body: dict[str, Any]) -> Any:
    return c.post(path, body, content_type="application/json")


def test_one_credential_one_tenant_decided_by_server(
    two_tenants: tuple[Seat, Seat], idp: FakeIssuer
) -> None:
    a, b = two_tenants
    _register(a, "pc-alpha")
    bind_all(a.tenant, "customers")
    with pytest.raises(clients.OtherTenant):
        _register(b, "pc-alpha")
    with use_clock(FixedClock(T0)):
        helper = _helper(idp, "pc-alpha")  # 토큰 시각도 시계를 따른다
        r = _post(
            helper,
            "/helper/snapshot/customers",
            {"tenant": "bravo", "digest": "h1", "rows": CUSTOMERS},
        )
    assert r.status_code == 200, r.content
    assert r.json() == {
        "sheet": "customers",
        "read_at": T0.isoformat(),
        "unchanged": False,
        "mismatches": ["C002"],
    }
    with with_tenant(a.tenant):
        assert SnapshotRow.objects.count() == 4
        assert [r.key for r in SnapshotRow.objects.filter(mismatch=True)] == ["C002", "C002"]
        assert not snapshots.writable("customers", "C002")
        assert snapshots.writable("customers", "C001")
        assert [c.code for c in reference.current().customers] == ["C001"]
    with with_tenant(b.tenant):
        assert SnapshotRow.objects.count() == 0

    # 해시가 같으면 본문 없이 — 읽은 시각만 서버 시각으로 새로
    with use_clock(FixedClock(T0 + timedelta(minutes=5))):
        r = _post(helper, "/helper/snapshot/customers", {"digest": "h1"})
        assert _post(helper, "/helper/snapshot/customers", {"digest": "h2"}).status_code == 400
    assert r.json()["unchanged"] is True
    assert r.json()["read_at"] == (T0 + timedelta(minutes=5)).isoformat()

    # 도우미가 꺼져도 마지막 사본과 읽은 시각이 확인할 건에 보인다
    page = a.client.get(a.url()).content.decode()
    assert "4/14 09:05" in page and "엑셀에 겹친 줄 2" in page
    assert "엑셀에 겹친 줄" not in b.client.get(b.url()).content.decode()


def test_jobs_claim_lease_and_idempotent_report(
    two_tenants: tuple[Seat, Seat], idp: FakeIssuer
) -> None:
    a, b = two_tenants
    _register(a, "pc-alpha")
    _register(b, "pc-bravo")
    with with_tenant(a.tenant):
        mine = jobs.create(Job.Kind.READ)
    with with_tenant(b.tenant):
        theirs = jobs.create(Job.Kind.READ)
    with use_clock(FixedClock(T0)):
        helper = _helper(idp, "pc-alpha")
        got = _post(helper, "/helper/jobs/claim", {}).json()["jobs"]
        assert [(j["id"], j["attempt"]) for j in got] == [(mine.id, 1)]
        assert _post(helper, "/helper/jobs/claim", {}).json()["jobs"] == []
        r = _post(helper, f"/helper/jobs/{theirs.id}/result", {"attempt": 1, "ok": True})
        assert r.status_code == 404  # B 의 일감 id 는 없는 것과 같다
    with use_clock(FixedClock(T0 + timedelta(minutes=3))):  # 기한 지남 → 다시 집힘
        again = _post(helper, "/helper/jobs/claim", {}).json()["jobs"]
        assert [(j["id"], j["attempt"]) for j in again] == [(mine.id, 2)]
        late = {"attempt": 1, "ok": True, "result": {"rows": 3}}
        assert _post(helper, f"/helper/jobs/{mine.id}/result", late).status_code == 409
        done = {"attempt": 2, "ok": True, "result": {"rows": 3}}
        assert _post(helper, f"/helper/jobs/{mine.id}/result", done).json()["status"] == "done"
        assert _post(helper, f"/helper/jobs/{mine.id}/result", done).status_code == 200
    with with_tenant(b.tenant):
        assert Job.objects.get().status == "open"


def test_disabled_credential_gets_401_next_request(
    two_tenants: tuple[Seat, Seat], idp: FakeIssuer
) -> None:
    a, _ = two_tenants
    _register(a, "pc-alpha")
    helper = _helper(idp, "pc-alpha")
    assert _post(helper, "/helper/jobs/claim", {}).status_code == 200
    disable_client(settings.AX_HELPER_ISSUER, "pc-alpha", principal=system_principal("test", "cli"))
    assert _post(helper, "/helper/jobs/claim", {}).status_code == 401


def test_people_and_machines_do_not_cross(two_tenants: tuple[Seat, Seat], idp: FakeIssuer) -> None:
    a, _ = two_tenants
    _register(a, "pc-alpha")
    assert _post(a.client, "/helper/jobs/claim", {}).status_code == 403  # 사람 세션
    helper = _helper(idp, "pc-alpha")
    for path in (a.url(), a.url("members/"), "/ops/tenants/"):
        assert helper.get(path).status_code == 302, path  # 기계 자격은 로그인이 아니다
    unknown = _helper(idp, "pc-nobody")
    assert _post(unknown, "/helper/jobs/claim", {}).status_code == 401


def test_begin_before_write_only_for_current_owner(
    two_tenants: tuple[Seat, Seat], idp: FakeIssuer
) -> None:
    a, _ = two_tenants
    _register(a, "pc-alpha")
    with with_tenant(a.tenant):
        job = jobs.create(Job.Kind.WRITE, {"sheet": "orders", "lines": []})
    with use_clock(FixedClock(T0)):
        helper = _helper(idp, "pc-alpha")
        got = _post(helper, "/helper/jobs/claim", {}).json()["jobs"][0]
        assert _post(helper, f"/helper/jobs/{job.id}/begin", {"attempt": 2}).status_code == 409
        r = _post(helper, f"/helper/jobs/{job.id}/begin", {"attempt": got["attempt"]})
        assert r.json()["status"] == "writing"
    with use_clock(FixedClock(T0 + timedelta(minutes=3))):  # 쓰는 중 기한 지남 → 결과 모름
        again = _post(helper, "/helper/jobs/claim", {}).json()["jobs"][0]
        assert (again["attempt"], again["payload"]["resume"]) == (2, True)


def test_begin_and_result_with_other_tenant_job_are_404(
    two_tenants: tuple[Seat, Seat], idp: FakeIssuer
) -> None:
    a, b = two_tenants
    _register(a, "pc-alpha")
    _register(b, "pc-bravo")
    with with_tenant(b.tenant):
        theirs = jobs.create(Job.Kind.WRITE, {"sheet": "orders", "lines": []})
    with use_clock(FixedClock(T0)):
        got = _post(_helper(idp, "pc-bravo"), "/helper/jobs/claim", {}).json()["jobs"][0]
        mine = _helper(idp, "pc-alpha")
        body = {"attempt": got["attempt"]}
        assert _post(mine, f"/helper/jobs/{theirs.id}/begin", body).status_code == 404
        done = body | {"ok": True, "result": {"rows": 1}}
        assert _post(mine, f"/helper/jobs/{theirs.id}/result", done).status_code == 404
    with with_tenant(b.tenant):
        assert Job.objects.get().status == "leased"  # B 의 일감은 그대로
