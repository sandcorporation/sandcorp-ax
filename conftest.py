"""시험 공통.

- 시험 본문(call)의 CPU 시간 한도: `TEST_CPU_LIMIT`(초, 기본 1.0, 0 이면 끔). CI 는 1.5.
  junit 속성 `cpu_seconds` 를 남긴다. 넘으면 한도를 올리지 말고 원인을 줄인다.
- 시험 마감: `TEST_DEADLINE`(에폭 초)이 지나면 남은 시험을 돌리지 않고 끝낸다 — 잡 한도에 잘리기
  전에 junit 을 남긴다.
- 벽시계 한도 배수: `TEST_TIMEOUT_SCALE`(기본 1)이 `timeout` 표시와 브라우저 기본 기다림을 늘린다.
  clock-ahead 만 준다(#494).
- 시험은 바깥 네트워크에 나가지 않는다.
"""

import json
import os
import re
import resource
import time
from collections.abc import Generator
from datetime import date, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, cast

import pytest
from django.db import connections
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase
from playwright.sync_api import (
    Browser,
    BrowserContext,
    Page,
    Playwright,
    Route,
    expect,
    sync_playwright,
)
from pytest_django import DjangoDbBlocker
from pytest_django.live_server_helper import LiveServer

from config.test_db_template import existing_template

if TYPE_CHECKING:
    from accounts.testing import Seat

_CPU_LIMIT_SECONDS = float(os.environ.get("TEST_CPU_LIMIT", "1.0"))
_DEADLINE = float(os.environ.get("TEST_DEADLINE", "0"))
TIMEOUT_SCALE = float(os.environ.get("TEST_TIMEOUT_SCALE") or "1")
PAGE_WAIT_MS = 2_500 * TIMEOUT_SCALE
if TIMEOUT_SCALE != 1:
    expect.set_options(timeout=5_000 * TIMEOUT_SCALE)  # Playwright 기본 5초
STATIC = Path(__file__).resolve().parent / "web" / "static"
_spent_key = pytest.StashKey[float]()
call_failed_key = pytest.StashKey[bool]()
_security_writes_seen = 0


def _cpu_seconds() -> float:
    children = resource.getrusage(resource.RUSAGE_CHILDREN)
    return time.process_time() + children.ru_utime + children.ru_stime


def pytest_runtest_setup(item: pytest.Item) -> None:
    if _DEADLINE and time.time() > _DEADLINE:  # noqa: TID251 — 벽시계 마감
        pytest.exit("시험 마감(TEST_DEADLINE)을 넘겼다 — 느린 시험을 줄인다", returncode=1)


def scale_timeouts(items: list[pytest.Item], scale: float) -> None:
    """`timeout` 표시가 있는 시험의 한도를 늘린다. `func_only` 같은 나머지 인자는 그대로 둔다."""
    for item in items:
        marker = item.get_closest_marker("timeout")
        if scale == 1 or marker is None:
            continue
        kwargs = dict(marker.kwargs)
        seconds = marker.args[0] if marker.args else kwargs.pop("timeout")
        scaled = pytest.mark.timeout(seconds * scale, *marker.args[1:], **kwargs)
        item.add_marker(scaled, append=False)  # 가장 가까운 표시가 이긴다


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    scale_timeouts(items, TIMEOUT_SCALE)


@pytest.hookimpl(wrapper=True)
def pytest_runtest_call(item: pytest.Item) -> Generator[None]:
    started = _cpu_seconds()
    try:
        return (yield)
    finally:
        item.stash[_spent_key] = _cpu_seconds() - started


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(
    item: pytest.Item, call: pytest.CallInfo[None]
) -> Generator[None, pytest.TestReport, pytest.TestReport]:
    report = yield
    if report.when == "call":
        item.stash[call_failed_key] = report.failed
    spent = item.stash.get(_spent_key, None)
    if report.when == "call" and spent is not None:
        item.user_properties.append(("cpu_seconds", round(spent, 3)))
        report.user_properties.append(("cpu_seconds", round(spent, 3)))
        if _CPU_LIMIT_SECONDS > 0 and spent > _CPU_LIMIT_SECONDS and report.passed:
            report.outcome = "failed"
            report.longrepr = (
                f"시험 본문이 CPU {spent:.2f}초를 썼다 — 한도 {_CPU_LIMIT_SECONDS:g}초"
                " (TEST_CPU_LIMIT). 원인을 찾아 줄인다; 한도를 늘리지 않는다."
            )
    return report


@pytest.fixture(scope="session", autouse=True)
def _preload_urlconf() -> None:
    """첫 요청의 URLconf·스키마 구성 비용을 어느 시험도 혼자 내지 않게 미리 치른다."""
    from django.urls import get_resolver

    _ = get_resolver().url_patterns


def _no_outside(host: str, port: int) -> list[str]:
    raise OSError(f"시험은 바깥에 나가지 않는다: {host}:{port}")


@pytest.fixture(scope="session", autouse=True)
def _offline() -> Generator[None]:
    import functools

    from sandcorp_kit.core.outbound import transport
    from sandcorp_kit.core.outbound.wire import Network

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(transport, "Network", functools.partial(Network, resolver=_no_outside))
        yield


@pytest.fixture(autouse=True)
def _isolated_kit() -> Generator[None]:
    """시험마다 키트 등록부·어댑터(메모리 저장소 포함)를 새로 만든다."""
    from sandcorp_kit.core.ext.testing import isolated

    with isolated():
        yield


@pytest.fixture(autouse=True)
def _forget_security_log(django_db_blocker: DjangoDbBlocker) -> None:
    """보안 기록은 별도 연결로 커밋돼 롤백 뒤에도 남는다 — 앞 시험의 것을 지운다."""
    global _security_writes_seen
    from sandcorp_kit.audit.security import separate_writes
    from sandcorp_kit.audit.testing import forget_committed_security_log

    if separate_writes() == _security_writes_seen:
        return
    with django_db_blocker.unblock():
        forget_committed_security_log()
    _security_writes_seen = separate_writes()


@pytest.fixture(scope="session")
def django_db_modify_db_settings(django_db_modify_db_settings_parallel_suffix: None) -> None:
    """`make db` 가 만든 템플릿이 있으면 시험 DB 를 복제한다. CI 는 `TEST_DB_TEMPLATE` 로 준다.
    시험 DB 를 만들기 직전에만 불려, DB 를 안 쓰는 시험은 DB 에 붙지 않는다."""
    from django.conf import settings

    if os.environ.get("TEST_DB_TEMPLATE") or os.environ.get("CI"):
        return
    database = cast("dict[str, Any]", settings.DATABASES["default"])
    if template := existing_template(database):
        database.setdefault("TEST", {})["TEMPLATE"] = template


# ── transactional 시험의 뒤처리: 쓴 표만 비운다 ─────────────────────────────────────────────
# Django 는 `transaction=True`·`live_server` 시험 뒤에 모든 표를 TRUNCATE 하고 post_migrate 를 다시
# 돈다. 여기서는 마이그레이션 직후의 표 내용과 견줘 달라진 표만 비운다. 처음부터 행이 있던 표
# (ContentType·권한 등)가 달라졌으면 Django 의 전체 flush 로 돌아간다 — 끝 상태는 늘 같다.
# `TRUNCATE … CASCADE` 는 쓰지 않는다: 테넌트·사용자를 참조하는 표의 마이그레이션 행까지 지워
# 모든 시험이 전체 flush 로 떨어진다(#480). FK 가 모두 커밋 때 검사라 한 트랜잭션의 DELETE 면 된다.


def _fingerprints(tables: list[str]) -> dict[str, str]:
    from django.db import connection

    quote = connection.ops.quote_name
    query = " UNION ALL ".join(
        f"SELECT %s, coalesce(md5(string_agg(t::text, ',' ORDER BY t::text)), '') "
        f"FROM {quote(table)} t"
        for table in tables
    )
    with connection.cursor() as cursor:
        cursor.execute(query, tables)
        return dict(cursor.fetchall())


def _changed(baseline: dict[str, str]) -> list[str]:
    """마이그레이션 직후와 달라진 표. 비어 있던 표는 행이 생겼는지만 본다(md5 보다 몇 배 싸다)."""
    from django.db import connection

    quote = connection.ops.quote_name
    empty = [table for table, value in baseline.items() if not value]
    with connection.cursor() as cursor:
        cursor.execute("SELECT " + ", ".join(f"EXISTS(SELECT 1 FROM {quote(t)})" for t in empty))
        dirty = [table for table, filled in zip(empty, cursor.fetchone(), strict=True) if filled]
    now = _fingerprints([table for table, value in baseline.items() if value])
    return dirty + [table for table, value in now.items() if value != baseline[table]]


def _flush_written(baseline: dict[str, str]) -> bool:
    """달라진 표를 비워 마이그레이션 직후로 되돌렸으면 True."""
    from django.db import connection, transaction

    dirty = _changed(baseline)
    if any(baseline[table] for table in dirty):
        return False
    if not dirty:
        return True
    quote = connection.ops.quote_name
    with transaction.atomic(), connection.cursor() as cursor:
        # 아직 도는 요청(live_server)의 쓰기는 TRUNCATE 처럼 기다렸다가 지운다.
        cursor.execute(f"LOCK TABLE {', '.join(map(quote, dirty))} IN EXCLUSIVE MODE")
        cursor.execute("; ".join(f"DELETE FROM {quote(table)}" for table in dirty))
    return not _changed(baseline)


_baseline: dict[str, str] = {}


@pytest.fixture(scope="session", autouse=True)
def _fast_flush() -> Generator[None]:
    # pytest-django 의 DB 뒤처리가 어느 순서로 끝나든 걸려 있게 session 동안 갈아 둔다.
    full = TransactionTestCase._fixture_teardown  # type: ignore[attr-defined]

    def teardown(case: TransactionTestCase) -> None:
        if _baseline and _flush_written(_baseline):
            return
        full(case)
        # post_migrate 가 행을 새 id 로 다시 만든다 — 다음 transactional 시험이 새로 기억한다.
        _baseline.clear()

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(TransactionTestCase, "_fixture_teardown", teardown)
        yield


@pytest.fixture(autouse=True)
def _remember_migrated_tables(request: pytest.FixtureRequest) -> None:
    """첫 transactional 시험이 쓰기 전의 표 내용을 기억한다."""
    marker = request.node.get_closest_marker("django_db")
    transactional = (marker is not None and marker.kwargs.get("transaction")) or (
        "live_server" in request.fixturenames
    )
    if transactional and not _baseline:
        request.getfixturevalue("django_db_setup")
        with request.getfixturevalue("django_db_blocker").unblock():
            from django.db import connection

            _baseline.update(
                _fingerprints(connection.introspection.django_table_names(only_existing=True))
            )


# ── 마이그레이션 왕복 시험 ────────────────────────────────────────────────────────────


class Executor(MigrationExecutor):
    """되돌릴 판을 전체 계획의 뒤에 둔다. 되돌리는 DB 작업은 그대로다. 마지막 판에서 옛 판까지 가는
    준비에 쓴다 — 판 한둘만 되돌릴 때는 모든 앱의 모형을 그린 뒤 시작해 오히려 CPU 가 더 든다.

    Django 는 첫 되돌릴 판 뒤의 판을 모두(되돌리지 않는 앱·kit 까지) 모형을 그린 채 다시 재생한다.
    되돌릴 판에는 남는 판이 기대지 않으므로 뒤로 보내도 순서가 맞다.
    """

    def _migrate_all_backwards(self, plan: Any, full_plan: Any, fake: bool) -> Any:
        undone = {migration for migration, _ in plan}
        late = sorted(full_plan, key=lambda step: step[0] in undone)
        return super()._migrate_all_backwards(plan, late, fake)  # type: ignore[misc]


# ── 테넌트 둘(격리 시험의 틀) ────────────────────────────────────────────────────────────


@pytest.fixture
def two_tenants(db: None) -> tuple[Seat, Seat]:
    from accounts.testing import seat

    return seat("alpha"), seat("bravo")


# ── e2e: 설치된 Chrome 과 띄운 서버 ──────────────────────────────────────────────────────


def _e2e_scope(fixture_name: str, config: pytest.Config) -> Literal["session", "module"]:
    """e2e 만 도는 실행(`-m e2e`)은 Playwright·Chrome 을 끝까지 쓴다 — 시험마다 새 문맥이라 상태가
    남지 않는다. 다른 시험과 섞이면 모듈마다 내린다(동기 API 의 이벤트 루프가 뒤 시험에 남는다)."""
    return "session" if config.getoption("markexpr") == "e2e" else "module"


@pytest.fixture(scope=_e2e_scope)
def playwright(
    django_db_setup: None, django_db_blocker: DjangoDbBlocker, live_server: LiveServer
) -> Generator[Playwright]:
    # Playwright 동기 API 는 이 스레드에 이벤트 루프를 둔다. 시험 DB 는 루프 전에 만들고
    # 루프 안의 연결은 여기서 닫는다. `sync_playwright()` 는 겹쳐 띄울 수 없어 모두 이것을 쓴다.
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("DJANGO_ALLOW_ASYNC_UNSAFE", "1")
        with sync_playwright() as started:
            yield started
            with django_db_blocker.unblock():
                connections.close_all()


@pytest.fixture(scope=_e2e_scope)
def browser(
    playwright: Playwright, django_db_blocker: DjangoDbBlocker, live_server: LiveServer
) -> Generator[Browser]:
    chrome = playwright.chromium.launch(
        channel="chrome",
        # 시험은 바깥에 나가지 않는다 — 브라우저 스스로의 요청도 이름을 못 푼다.
        args=["--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE localhost"],
    )
    with django_db_blocker.unblock():
        _warm_up(chrome, live_server.url)
    yield chrome
    chrome.close()


def _new_context(browser: Browser, url: str, *, touch: bool = False) -> BrowserContext:
    context = browser.new_context(base_url=url, has_touch=touch, is_mobile=touch)
    context.route(lambda u: not u.startswith(url), lambda route: route.abort())
    # 정적 파일(디자인 시스템·글꼴 조각)은 시험마다 새 문맥이라 캐시가 비어 Django 가 수십 번
    # 내준다. 같은 파일을 브라우저 쪽에서 바로 내줘 서버 CPU 를 화면 그리기에만 쓰게 한다.
    assets = f"{url}/assets/"
    context.route(
        lambda u: u.startswith(assets),
        lambda route: route.fulfill(
            path=STATIC / route.request.url.removeprefix(assets).split("?", 1)[0]
        ),
    )
    context.tracing.start(screenshots=True, snapshots=True)
    return context


def _warm_up(browser: Browser, url: str) -> None:
    """새 Chrome 의 첫 쪽 비용(렌더러 기동, CSS·글꼴을 디스크에서 처음 읽기, 낭독기 이름 계산)을
    어느 시험도 혼자 내지 않게 미리 치른다. 새 러너에선 이것만으로 시험 본문 3초를 넘겼다."""
    context = _new_context(browser, url)
    page = context.new_page()
    page.goto("/warm-up")  # 없는 주소 — 404 화면도 앱과 같은 틀(web/base.html)이고 DB 를 안 쓴다
    page.get_by_role("link", name="첫 화면으로").focus()
    page.keyboard.press("Tab")
    page.evaluate("document.fonts.ready.then(() => true)")
    context.tracing.stop()
    context.close()


@pytest.fixture
def page(
    browser: Browser, live_server: LiveServer, request: pytest.FixtureRequest
) -> Generator[Page]:
    context = _new_context(browser, live_server.url)
    opened = context.new_page()
    opened.set_default_timeout(PAGE_WAIT_MS)
    yield opened
    # 추적 파일은 실패한 시험만 남긴다.
    failed = request.node.stash.get(call_failed_key, False)
    trace = Path("test-results") / f"{request.node.name}.zip" if failed else None
    context.tracing.stop(path=trace)
    context.close()


class HeldScript:
    """`/assets/ax/ax.js` 를 `hold()` 뒤부터 붙잡아 둔다 — 실제 브라우저는 이동마다 ax.js 를
    다시 확인(no-cache)해 그 왕복 동안 쪽이 그려진 채 사용자가 키를 친다. `release()` 로 내준다."""

    def __init__(self, page: Page) -> None:
        self.on = False
        self.held: list[Route] = []
        page.route("**/assets/ax/ax.js", self._take)

    def _take(self, route: Route) -> None:
        if self.on:
            self.held.append(route)
        else:
            route.fulfill(path=STATIC / "ax" / "ax.js")

    def hold(self) -> None:
        self.on = True

    def release(self) -> None:
        self.on = False
        while self.held:
            self.held.pop().fulfill(path=STATIC / "ax" / "ax.js")


@pytest.fixture
def slow_js(page: Page) -> HeldScript:
    return HeldScript(page)


RECORDED_DRAFTS = Path(__file__).parent / "orders/tests/data/drafts.json"
_DATES = re.compile(r"\d{4}-\d{2}-\d{2}")


def _moved(draft: dict[str, Any], by: timedelta) -> dict[str, Any]:
    """녹화한 날에서 붙여넣은 날까지 날짜를 민다."""
    if not by:
        return draft

    def move(value: str) -> str:
        return _DATES.sub(lambda m: (date.fromisoformat(m[0]) + by).isoformat(), value)

    out = {**draft, "date": move(draft["date"]), "delivery_date": move(draft["delivery_date"])}
    if asks := draft.get("asks"):
        out["asks"] = [{**a, "options": [move(x) for x in a["options"]]} for a in asks]
    return out


@pytest.fixture
def recorded_drafts(monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> None:
    """붙여넣은 글이 녹화한 초안이 된다 — 읽기가 아니라 화면·확인 길을 보는 시험만.

    녹화본은 새 초안 꼴이고, 옛 초안만 갖는 물음·알림을 보는 것은 저장된 옛 꼴(`questions` 칸 없음)
    그대로다. 없는 글은 실패한다 — 새 글을 보는 시험은 초안을 만들어 심는다(`test_card_draft`).
    """
    from intake.flows import Flow
    from orders import draft as drafting
    from orders import ledger, reference, services
    from orders.flow import OrderFlow

    recorded = json.loads(RECORDED_DRAFTS.read_text())
    mine = recorded["by_test"].get(request.module.__name__, {})

    def drafts(self: OrderFlow, text: str, today: str) -> list[tuple[str, dict[str, Any]]]:
        text = text.replace("\r\n", "\n")  # 화면의 입력칸은 CRLF 로 보낸다
        entry = mine.get(text) or recorded["drafts"].get(text)
        assert entry, f"녹화한 초안이 없는 글: {text!r}"
        by = date.fromisoformat(today) - date.fromisoformat(entry["day"])
        ref, rows = reference.current(), services.draft_ledger()
        out = []
        for original, saved in entry["drafts"]:
            draft = drafting.draft_from_dict(_moved(saved, by))
            if draft.ref_past:
                draft.past_orders = ledger.past_orders(ref, draft, rows)
            ledger.refresh_links(ref, draft, rows)
            out.append((original, drafting.draft_to_dict(draft)))
        return out

    monkeypatch.setattr(OrderFlow, "drafts", drafts)
    monkeypatch.setattr(OrderFlow, "queue_read", Flow.queue_read)
    monkeypatch.setattr(OrderFlow, "reading_state", "")
