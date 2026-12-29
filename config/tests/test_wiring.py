"""아래 앱이 부르는 위 앱의 일 — 앱 ready 의 등록. web(`config.wsgi`)·worker·관리 명령은 모두
`django.setup()` 으로 뜨므로, 새 프로세스에서 그것만 한 뒤의 등록을 본다."""

from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

from accounts import screens, tenants
from connector import jobs, snapshots
from connector.models import Job
from intake import flows, retention, slack_link

ROOT = Path(__file__).resolve().parents[2]

PROBE = """
import json
import django
django.setup()
from django.conf import settings
from django.utils.module_loading import import_string
from sandcorp_kit.core import outbox
from sandcorp_kit.jobs import registry
from accounts import screens, tenants
from connector import jobs, snapshots
from intake import flows, retention, slack_link, writes

def name(f):
    return f"{f.__module__}.{f.__qualname__}"

print(json.dumps({
    "disposable": [m._meta.label for m in tenants._disposable],
    "screens": name(type(screens.screens())),
    "write_reports": [name(f) for f in jobs._write_reports],
    "row_checks": [name(f) for f in snapshots._row_checks],
    "copy_hooks": [name(f) for f in snapshots._copy_hooks],
    "channel_store": name(type(slack_link.store())),
    "proposal_purges": [name(f) for f in retention._proposal_purges],
    "customer_pages": [
        key for key, f in flows._flows.items()
        if type(f).customer_url is not flows.Flow.customer_url
    ],
    "job_followers": bool(writes.FOLLOWERS),
    "reply_handler": name(type(outbox.handler_for("intake.reply"))),
    "look_unknown": name(registry.get("connector.look_unknown").func),
    "delivery_hook": name(import_string(settings.AX_MAIL_HOOKS["delivery"])),
}))
"""


@pytest.fixture(scope="module")
def fresh() -> dict[str, object]:
    done = subprocess.run(
        [sys.executable, "-c", PROBE], cwd=ROOT, capture_output=True, text=True, check=False
    )
    assert done.returncode == 0, done.stderr
    found: dict[str, object] = json.loads(done.stdout.splitlines()[-1])
    return found


def test_setup_alone_wires_every_app(fresh: dict[str, object]) -> None:
    assert fresh == {
        "disposable": ["connector.Job", "connector.SheetBinding", "connector.ColumnMap"],
        "screens": "intake.screens.IntakeScreens",
        "write_reports": ["intake.writes.follow"],
        "row_checks": ["intake.flows.row_problem"],
        "copy_hooks": ["intake.flows.copied"],
        "channel_store": "slack.link.ChannelRows",
        "proposal_purges": ["proposals.retention.purge"],
        "customer_pages": ["orders"],
        "job_followers": True,
        "reply_handler": "intake.replies.ReplyHandler",
        "look_unknown": "intake.jobs.look_unknown",
        "delivery_hook": "intake.replies.on_delivery",
    }


@pytest.mark.parametrize(
    "call",
    [
        lambda: tenants.occupied([]),
        screens.screens,
        lambda: jobs.write_reported(Job()),
        lambda: snapshots.row_problem("orders", "1", {}),
        lambda: snapshots.copied("orders", []),
        slack_link.store,
        retention.purge,
        lambda: flows.customer_url("C001"),
    ],
    ids=[
        "tenant-rows",
        "screens",
        "write-report",
        "row-check",
        "copy",
        "channels",
        "proposals",
        "customer-page",
    ],
)
def test_missing_registration_is_an_error(
    monkeypatch: pytest.MonkeyPatch, call: Callable[[], object]
) -> None:
    monkeypatch.setattr(tenants, "_disposable", {})
    monkeypatch.setattr(screens, "_screens", None)
    monkeypatch.setattr(jobs, "_write_reports", [])
    monkeypatch.setattr(snapshots, "_row_checks", [])
    monkeypatch.setattr(snapshots, "_copy_hooks", [])
    monkeypatch.setattr(slack_link, "_store", None)
    monkeypatch.setattr(retention, "_proposal_purges", [])
    monkeypatch.setattr(flows, "_flows", {})
    with pytest.raises(RuntimeError, match="등록되지 않았"):
        call()
