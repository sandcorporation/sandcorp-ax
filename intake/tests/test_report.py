"""경영진 한 장 보고서(원장에서 네 수)와 격리 마무리: A 의 것이 B 의 화면·API·PDF·도우미에 0건."""

import json
import sys
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from django.conf import settings
from django.test import Client
from sandcorp_kit.ai.usage import MONTHLY_COST_RULE
from sandcorp_kit.auth.outbound import use_network
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import FeatureUnavailable
from sandcorp_kit.core.ops import system_principal, trusted_entry
from sandcorp_kit.documents import render
from sandcorp_kit.usage.limits import set_limit

from accounts.testing import Seat, assert_closed, assert_isolated, seat
from connector import clients
from connector.testing import HELPER_IDP
from intake import flows, report
from intake.models import LedgerEntry, Message
from orders import reference

pytestmark = pytest.mark.usefixtures("recorded_drafts")

DATA = Path(__file__).parents[2] / "orders" / "tests" / "data" / "reference.json"
T0 = datetime(2026, 4, 14, 0, 0, tzinfo=UTC)
APRIL = date(2026, 4, 1)
DAY = "--------------- 2026년 4월 14일 화요일 ---------------\n"
BATCH = (
    "[선우길] [오전 5:50] 상토 삼십포\n[반영순] [오전 7:02] 진딧물약 세병 오늘 꼭\n"
    "[박말순] [오전 7:10] 원문알파 석회고토 다섯포"
)
# 가짜 렌더러: 받은 HTML 을 PDF 머리 뒤에 그대로 낸다(글꼴은 허용 목록의 것).
FAKE_CHILD = (
    "import json,sys;p=json.load(sys.stdin);"
    'sys.stdout.write(json.dumps({"ok":True,"pages":1,"fonts":["Pretendard"],"refused":{}}));'
    'sys.stdout.write("\\n%PDF-1.7\\n"+p["html"])'
)


@pytest.fixture
def fake_renderer() -> Iterator[None]:
    with render.use_command([sys.executable, "-I", "-c", FAKE_CHILD]):
        yield


def _confirm(s: Seat, m: Message, at: timedelta) -> None:
    d = m.draft
    form = {
        "kind": d["kind"],
        "customer": d["customer"]["code"] or "",
        "lines": str(len(d["lines"])),
        "delivery_date": d["delivery_date"],
        "note": d["note"],
        "link": d["selected_links"],
    }
    for i, x in enumerate(d["lines"]):
        form |= {f"code-{i}": x["code"] or "", f"qty-{i}": str(x["qty"]), f"unit-{i}": x["unit"]}
    with with_tenant(s.tenant):
        form["draft-version"] = flows.version(m)
    with use_clock(FixedClock(T0 + at)):
        assert s.client.post(s.url(f"m/{m.id}/"), form).status_code == 303


def _step(s: Seat, m: Message, action: str, at: timedelta) -> None:
    with use_clock(FixedClock(T0 + at)):
        assert s.client.post(s.url(f"m/{m.id}/"), {"action": action}).status_code == 303


def _month_of_work(s: Seat) -> None:
    """세 건 붙여넣기: 하나 보류 뒤 확인, 하나 확인, 하나 버림 + 쓰기 실패·불일치·AI 두 번."""
    with with_tenant(s.tenant):
        reference.replace(json.loads(DATA.read_text()))
    with use_clock(FixedClock(T0)):
        assert s.client.post(s.url(), {"text": DAY + BATCH}).status_code == 303
    with with_tenant(s.tenant):
        first, second, third = Message.objects.order_by("position")
    _step(s, first, "hold", timedelta(seconds=5))
    _step(s, third, "skip", timedelta(seconds=8))
    _confirm(s, second, timedelta(seconds=20))
    _confirm(s, first, timedelta(seconds=60))  # 보류 건은 확인된 시점에
    with with_tenant(s.tenant):
        for action, data in (
            (LedgerEntry.Action.WRITE_FAILED, {}),
            (LedgerEntry.Action.WRITE_MISMATCH, {}),
            (LedgerEntry.Action.AI_SUGGESTED, {"cost_usd": "0.0125"}),
            (LedgerEntry.Action.AI_SUGGESTED, {"cost_usd": "0.0200"}),
        ):
            LedgerEntry.objects.create(at=T0 + timedelta(hours=1), action=action, data=data)
        LedgerEntry.objects.create(at=datetime(2026, 5, 1, tzinfo=UTC), action="confirmed")


def test_four_numbers_from_the_ledger(two_tenants: tuple[Seat, Seat]) -> None:
    a, b = two_tenants
    _month_of_work(a)
    with with_tenant(a.tenant):
        r = report.build(APRIL)
    assert (r.confirmed, r.skipped, r.failed, r.mismatch) == (2, 1, 1, 1)
    assert r.seconds == 30  # (60초 − 0) ÷ 2건, 버린 건 빼고
    assert (r.ai_runs, r.ai_cost_usd) == (2, Decimal("0.0325"))
    with with_tenant(b.tenant):
        empty = report.Report(APRIL, 0, 0, None, 0, 0, 0, Decimal(0), Decimal(36))
        assert report.build(APRIL) == empty  # 한도는 키트 기본 $36
    assert report.month_of("2026-04") == APRIL and report.month_of("엉뚱").day == 1


def test_pdf_and_screen_show_the_month(two_tenants: tuple[Seat, Seat], fake_renderer: None) -> None:
    a, _ = two_tenants
    _month_of_work(a)
    page = a.client.get(a.url("report/?month=2026-04")).content.decode()
    assert 'aria-current="page">보고서' in page and "30초" in page and "$0.03" in page
    r = a.client.get(a.url("report.pdf?month=2026-04"))
    assert r["Content-Type"] == "application/pdf"
    body = r.content.decode()
    assert body.startswith("%PDF-") and "2026년 4월" in body
    assert "2건" in body and "버림 1건" in body and "1건 · 1건" in body and "30초" in body

    staff = seat("alpha-staff", role="staff")
    assert staff.client.get(staff.url("report/")).status_code == 403


def test_tenant_a_never_reaches_b(two_tenants: tuple[Seat, Seat], fake_renderer: None) -> None:
    a, b = two_tenants
    _month_of_work(a)
    needles = ["원문알파", "박말순", "선우길", "0.03", "30초"]
    assert_isolated(
        b,
        ["", "handoffs/", "prices/", "dispatch/?day=2026-04-14", "report/?month=2026-04",
         "report.pdf?month=2026-04", "api/pastes", "api/messages"],
        needles,
    )  # fmt: skip
    assert_closed(b, a, ["", "report/", "report.pdf", "dispatch/", "api/pastes"])

    with with_tenant(a.tenant):
        assert Message.objects.filter(state="confirmed").count() == 2  # A 에는 도우미 일감이 있다
    clients.register(b.tenant, "pc-bravo", principal=system_principal("test", "cli"))
    token = HELPER_IDP.token("client:pc-bravo", client_id="pc-bravo", scope="helper.run")
    helper = Client(HTTP_AUTHORIZATION=f"Bearer {token}", HTTP_X_HELPER_VERSION="0.1.0")
    with use_network(HELPER_IDP.network), use_clock(FixedClock(T0 + timedelta(hours=2))):
        got = helper.post("/helper/jobs/claim", {}, content_type="application/json")
    assert got.status_code == 200 and got.json()["jobs"] == []
    assert settings.AX_HELPER_ISSUER


def test_real_renderer_makes_one_korean_page() -> None:
    try:
        render.require_renderer()
    except FeatureUnavailable:
        pytest.skip("WeasyPrint 를 쓸 수 없는 환경")
    pdf = report.pdf(report.Report(APRIL, 3, 1, 42.0, 0, 1, 2, Decimal("0.5"), None), "알파 농약사")
    assert pdf.startswith(b"%PDF-")


def test_report_shows_spend_with_the_limit(
    two_tenants: tuple[Seat, Seat], fake_renderer: None
) -> None:
    a, _ = two_tenants
    _month_of_work(a)
    page = a.client.get(a.url("report/?month=2026-04")).content.decode()
    assert "$0.03" in page and "월 AI 한도</dt>" in page and "$36.00" in page
    assert (
        "월 AI 한도</dt><dd>$36.00</dd>"
        in a.client.get(a.url("report.pdf?month=2026-04")).content.decode()
    )

    with with_tenant(a.tenant):
        set_limit(
            system_principal("test", "cli"),
            MONTHLY_COST_RULE,
            limit=36_000_000,
            enabled=False,
            reason="시험: 한도 끔",
            entry=trusted_entry("cli"),
        )
    page = a.client.get(a.url("report/?month=2026-04")).content.decode()
    assert "한도 없음" in page and "$36.00" not in page
