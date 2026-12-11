"""맞춤 내려받기: `GET helper/map`, 판이 오르면 다시 받기, 쓰기 일감은 만들 때 맞춤으로,
맞춤 없는 테넌트는 설정 파일 값, 거절된 시트가 다른 시트를 막지 않기."""

import logging
from collections.abc import Iterator
from typing import Any

import pytest
from django.test import Client, override_settings
from sandcorp_kit.auth.outbound import use_network
from sandcorp_kit.auth.testing import FakeIssuer
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.ops import system_principal

from accounts.testing import Seat
from axhelper.excel import FakeExcel, SheetMap
from axhelper.loop import Helper
from connector import clients, jobs, snapshots
from connector.fake_helper import LocalServer
from connector.models import ColumnMap, Job, SheetBinding
from connector.testing import HELPER_IDP, bind

CUSTOMERS = SheetMap(tab="거래처", id_col="A", columns={"name": "B", "village": "C"})
PRODUCTS = SheetMap(tab="품목", id_col="A", columns={"name": "B", "unit": "C"})
MOVED = {"tab": "거래처", "id_col": "A", "header_row": 1, "columns": {"name": "D", "village": "C"}}


@pytest.fixture
def idp() -> Iterator[FakeIssuer]:
    with use_network(HELPER_IDP.network):
        yield HELPER_IDP


@pytest.fixture(autouse=True)
def fake_helper_on() -> Iterator[None]:
    with override_settings(AX_FAKE_HELPER=True):
        yield


def _book() -> FakeExcel:
    return FakeExcel(
        {
            "거래처": {
                1: {"A": "id", "B": "거래처", "C": "마을", "D": "새 이름 칸"},
                2: {"A": "C001", "B": "박말순", "C": "솔내읍", "D": "박말순(새 칸)"},
            },
            "품목": {1: {"A": "id"}, 2: {"A": "F01", "B": "복합비료", "C": "포"}},
        }
    )


def _move_name_column(seat: Seat) -> None:
    """거래처 이름 칸을 B열에서 D열로 옮기고 판을 올린다."""
    with with_tenant(seat.tenant):
        ColumnMap.objects.filter(kind="customers", model_field="name").update(column="D")
        SheetBinding.objects.filter(kind="customers").update(version=2)


def _rename_job(seat: Seat, name: str) -> Job:
    with with_tenant(seat.tenant):
        lines = [{"id": "C001", "cells": {"name": name}}]
        return jobs.create(Job.Kind.WRITE, {"sheet": "customers", "lines": lines})


def _copied_name(seat: Seat) -> str:
    with with_tenant(seat.tenant):
        return str(dict(snapshots.rows("customers"))["C001"]["name"])


def test_map_is_served_only_to_helper_run(two_tenants: tuple[Seat, Seat], idp: FakeIssuer) -> None:
    a, b = two_tenants
    clients.register(a.tenant, "pc-alpha", principal=system_principal("test", "cli"))
    bind(a.tenant, {"customers": CUSTOMERS})
    bind(b.tenant, {"products": PRODUCTS})

    def get(scope: str) -> Any:
        token = idp.token("client:pc-alpha", client_id="pc-alpha", scope=scope)
        return Client(HTTP_AUTHORIZATION=f"Bearer {token}").get("/helper/map")

    r = get("helper.run")
    assert r.status_code == 200
    assert r.json() == {
        "version": 1,
        "sheets": {
            "customers": {
                "tab": "거래처",
                "id_col": "A",
                "header_row": 1,
                "columns": {"name": "B", "village": "C"},
            }
        },
    }
    assert get("").status_code == 403
    assert a.client.get("/helper/map").status_code == 403  # 사람 세션
    assert Client().get("/helper/map").status_code in (401, 403)


def test_new_version_is_fetched_on_the_next_claim_and_snapshot_resent(
    two_tenants: tuple[Seat, Seat],
) -> None:
    a, _ = two_tenants
    bind(a.tenant, {"customers": CUSTOMERS})
    helper = Helper(LocalServer(a.tenant), _book(), {"customers": CUSTOMERS})
    helper.send_snapshots()  # 켤 때 받는다
    assert helper.map_version == 1
    assert _copied_name(a) == "박말순"

    _move_name_column(a)
    assert helper.tick() == 0  # 일감이 없어도 claim 응답의 판을 본다
    assert helper.map_version == 2
    assert helper.mapped["customers"].columns == MOVED["columns"]
    assert helper.sent == {}
    helper.send_snapshots()
    assert _copied_name(a) == "박말순(새 칸)"


def test_write_job_uses_the_map_it_was_made_with(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    bind(a.tenant, {"customers": CUSTOMERS})
    excel = _book()
    helper = Helper(LocalServer(a.tenant), excel, {})  # 설정 파일에 시트가 없어도 맞춤으로 돈다
    job = _rename_job(a, "박말순 농원")
    _move_name_column(a)

    assert helper.tick() == 1
    assert excel.saved["거래처"][2]["B"] == "박말순 농원"  # 만들 때의 B열
    assert excel.saved["거래처"][2]["D"] == "박말순(새 칸)"
    with with_tenant(a.tenant):
        job.refresh_from_db()
        assert job.status == "done"
    assert _copied_name(a) == "박말순(새 칸)"  # 쓰기 직후 사본은 최신 판

    _rename_job(a, "새 판 이름")
    assert helper.tick() == 1
    assert excel.saved["거래처"][2]["D"] == "새 판 이름"


def test_tenant_without_map_runs_on_the_config_file(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    excel = _book()
    helper = Helper(LocalServer(a.tenant), excel, {"customers": CUSTOMERS})
    job = _rename_job(a, "박말순 농원")
    assert "map" not in job.payload

    assert helper.tick() == 1
    assert (helper.map_version, helper.mapped) == (0, {})
    assert excel.saved["거래처"][2]["B"] == "박말순 농원"
    with with_tenant(a.tenant):
        job.refresh_from_db()
        assert job.status == "done"


def test_rejected_sheet_does_not_stop_the_others_and_is_retried(
    two_tenants: tuple[Seat, Seat], caplog: pytest.LogCaptureFixture
) -> None:
    a, _ = two_tenants
    bind(a.tenant, {"customers": CUSTOMERS})  # 품목은 맞춤이 없어 거절된다
    helper = Helper(LocalServer(a.tenant), _book(), {"products": PRODUCTS, "customers": CUSTOMERS})
    with caplog.at_level(logging.WARNING, logger="axhelper"):
        assert list(helper.send_snapshots()) == ["customers"]
        helper.send_snapshots()
    assert "맞춤이 확인되지 않은 시트" in helper.rejected["products"]
    assert len([r for r in caplog.records if "products" in r.getMessage()]) == 1
    assert _copied_name(a) == "박말순"

    with with_tenant(a.tenant):
        job = jobs.create(Job.Kind.READ)
    assert helper.tick() == 1
    with with_tenant(a.tenant):
        job.refresh_from_db()
        assert job.status == "done"
        assert list(job.result["sheets"]) == ["customers"]
        assert list(job.result["rejected"]) == ["products"]

    bind(a.tenant, {"products": PRODUCTS})  # 맞춤이 생기면 다음 바퀴에 들어간다
    assert set(helper.send_snapshots()) == {"customers", "products"}
    assert helper.rejected == {}
