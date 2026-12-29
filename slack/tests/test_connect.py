"""Slack 연결·채널·끊기·토큰 무효 — kit 가짜 Slack 으로(시나리오 1·2·3·12, #79)."""

from __future__ import annotations

import json
from collections.abc import Generator
from urllib.parse import parse_qs, urlsplit

import pytest
from django.test import Client
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.perm.models import Role, RoleAssignment
from sandcorp_kit.slack import fake, signing
from sandcorp_kit.slack.models import SlackCard, SlackInstallation

from accounts.notices import NOTICE_KEY
from accounts.testing import Seat, seat
from intake.models import Message
from orders import reference
from orders.tests.test_confirm_box import BATCH, DATA, _form
from slack.cards import CASE
from slack.link import BACK_KEY
from slack.models import SlackChannels

pytestmark = pytest.mark.usefixtures("recorded_drafts")

PAGE = "settings/flow/"
TEAM = "T0HANBIT"
SECRET = "test-only-slack-signing-secret"


@pytest.fixture(autouse=True)
def _fake() -> Generator[None]:
    fake.reset()
    yield
    fake.reset()


@pytest.fixture
def admin(db: None) -> Seat:
    return seat("alpha", role="admin")


def _start(who: Seat) -> str:
    r = who.client.post(who.url(PAGE), {"action": "connect"})
    assert r.status_code == 303
    url = urlsplit(r["Location"])
    assert (url.netloc, url.path) == ("slack.com", "/oauth/v2/authorize")
    return parse_qs(url.query)["state"][0]


def _callback(client: Client, **query: str) -> str:
    """Slack 이 돌려보낸 콜백 → 돌아오기 → 흐름 설정. 마지막 화면 본문."""
    r = client.get("/kit/slack/oauth/callback/", query)
    assert r.status_code == 302
    assert r["Location"].startswith("/slack/back/?slack=")
    back = client.get(r["Location"])
    assert back.status_code == 303
    page = client.get(back["Location"])
    assert page.status_code == 200
    return page.content.decode()


def _connect(who: Seat, team: str = TEAM, code: str = "code-1", name: str = "") -> str:
    found = fake.grant(
        code, team, bot_token=f"xoxb-{team}-{code}", channels=("C1", "C2"), team_name=name
    )
    found.names.update({"C1": "주문-접수", "C2": "ax-관리"})
    return _callback(who.client, code=code, state=_start(who))


def _channels(who: Seat) -> SlackChannels:
    with with_tenant(who.tenant):
        return SlackChannels.current()


def _event(kind: str, team: str = TEAM, **headers: str) -> int:
    body = json.dumps(
        {
            "type": "event_callback",
            "team_id": team,
            "event_time": int(now().timestamp()) + 1,
            "event": {"type": kind, "tokens": {"bot": ["U0BOT"]}},
        }
    ).encode()
    ts = str(int(now().timestamp()))
    return (
        Client()
        .post(
            "/kit/slack/events/",
            body,
            content_type="application/json",
            headers={
                "X-Slack-Request-Timestamp": ts,
                "X-Slack-Signature": signing.sign(SECRET, ts, body),
                **headers,
            },
        )
        .status_code
    )


HEAD_FOCUSED = '<h2 id="sl-h" class="ax-sec-title" tabindex="-1" data-focus>Slack</h2>'


def test_connect_shows_workspace_and_who(admin: Seat) -> None:
    body = _connect(admin)
    assert "Slack을 연결했습니다" in body
    assert '<span class="sc-badge sc-badge--success">연결됨</span>' in body
    assert TEAM in body
    assert "admin" in body  # 연결한 사람
    assert '<option value="C1"># 주문-접수</option>' in body
    assert HEAD_FOCUSED in body  # 허락에서 돌아오면 초점은 Slack 칸 제목(#120)


def test_workspace_shows_team_name(admin: Seat) -> None:
    body = _connect(admin, name="한빛상사")
    assert "<strong>한빛상사</strong>" in body
    assert f"<strong>{TEAM}</strong>" not in body


def test_cancel_leaves_connect_again(admin: Seat) -> None:
    state = _start(admin)
    body = _callback(admin.client, error="access_denied", state=state)
    assert "Slack 연결을 취소했습니다." in body
    assert HEAD_FOCUSED in body
    assert ">Slack 연결</button>" in body
    assert not SlackInstallation.objects.exists()


def test_tampered_state_is_refused(admin: Seat) -> None:
    fake.grant("code-1", TEAM)
    body = _callback(admin.client, code="code-1", state=_start(admin) + "0")
    assert "연결 요청이 맞지 않습니다. 이 화면에서 다시 연결하세요." in body
    assert ">Slack 연결</button>" in body
    assert not SlackInstallation.objects.exists()


def test_state_from_someone_else_is_refused(admin: Seat) -> None:
    other = seat("alpha", role="admin", email="other@alpha.example.test")
    fake.grant("code-1", TEAM)
    state = _start(admin)
    r = other.client.get("/kit/slack/oauth/callback/", {"code": "code-1", "state": state})
    assert "reason=state_mismatch" in r["Location"]
    assert not SlackInstallation.objects.exists()
    # 남이 써 본 state 도 시작한 사람에게는 그대로 통한다.
    assert "Slack을 연결했습니다" in _callback(admin.client, code="code-1", state=state)


def test_state_needs_flow_manage_still(admin: Seat) -> None:
    state = _start(admin)
    staff = Role.objects.get(tenant=None, key="staff")
    RoleAssignment.objects.filter(membership__user=admin.user).update(role=staff)
    fake.grant("code-1", TEAM)
    r = admin.client.get("/kit/slack/oauth/callback/", {"code": "code-1", "state": state})
    assert "reason=state_mismatch" in r["Location"]


def test_workspace_of_another_company_is_refused(admin: Seat) -> None:
    other = seat("bravo", role="admin")
    _connect(other)
    body = _connect(admin, code="code-2")
    assert "이 워크스페이스는 이미 다른 AX 회사에 연결돼 있습니다." in body
    assert ">Slack 연결</button>" in body


def test_slack_error_offers_connect_again(admin: Seat) -> None:
    body = _callback(admin.client, code="no-such-code", state=_start(admin))
    assert "Slack이 연결을 끝내지 못했습니다." in body
    assert ">Slack 연결</button>" in body


def test_back_without_a_started_connection_goes_home_and_says_so(admin: Seat) -> None:
    r = admin.client.get("/slack/back/?slack=connected")
    assert (r.status_code, r["Location"]) == (303, "/")
    assert "연결을 시작한 기록이 없습니다" in admin.client.session[NOTICE_KEY]["text"]


def test_back_says_connected_only_when_the_install_is_live(admin: Seat) -> None:
    session = admin.client.session
    session[BACK_KEY] = ["alpha"]
    session.save()
    r = admin.client.get("/slack/back/?slack=connected")  # 설치 줄이 없는데 질의만 connected
    assert r["Location"].endswith(PAGE)
    assert "Slack이 연결을 끝내지 못했습니다." in admin.client.get(r["Location"]).content.decode()


def test_back_reads_an_old_session_value_that_is_a_plain_string(admin: Seat) -> None:
    _connect(admin)
    session = admin.client.session
    session[BACK_KEY] = "alpha"  # 목록이 되기 전의 세션 값
    session.save()
    r = admin.client.get("/slack/back/?slack=connected")
    assert r["Location"].endswith(f"/t/alpha/{PAGE}")
    assert admin.client.session[BACK_KEY] == []


def test_two_tabs_return_to_the_tenant_that_was_connected(admin: Seat) -> None:
    _connect(admin)  # alpha 연결이 끝났고, 다른 탭에서 bravo 연결을 시작해 둔 상태
    session = admin.client.session
    session[BACK_KEY] = ["alpha", "bravo"]
    session.save()
    r = admin.client.get("/slack/back/?slack=connected")
    assert r["Location"].endswith(f"/t/alpha/{PAGE}")
    assert admin.client.session[BACK_KEY] == ["bravo"]  # 아직 안 돌아온 쪽은 남는다


def test_channels_are_saved_per_tenant(admin: Seat) -> None:
    _connect(admin)
    r = admin.client.post(admin.url(PAGE), {"action": "channels", "work": "C1", "admin": "C2"})
    assert r.status_code == 303
    s = _channels(admin)
    assert (s.work_channel_id, s.work_channel_name) == ("C1", "주문-접수")
    assert (s.admin_channel_id, s.admin_channel_name) == ("C2", "ax-관리")
    assert _channels(seat("bravo", role="admin")).work_channel_id == ""


def test_no_channel_with_the_app(admin: Seat) -> None:
    fake.grant("code-1", TEAM, bot_token="xoxb-empty", channels=())
    body = _callback(admin.client, code="code-1", state=_start(admin))
    assert body.count("앱을 초대한 채널이 없습니다.") == 2


def test_disconnect_clears_token_and_channels(admin: Seat) -> None:
    _connect(admin)
    admin.client.post(admin.url(PAGE), {"action": "channels", "work": "C1", "admin": "C2"})
    r = admin.client.post(admin.url(PAGE), {"action": "disconnect"})
    assert r.status_code == 303
    row = SlackInstallation.objects.get()
    assert (row.status, str(row.bot_token)) == ("disconnected", "")
    assert _channels(admin).work_channel_id == ""
    body = admin.client.get(admin.url(PAGE)).content.decode()
    assert "Slack 연결을 끊었습니다." in body
    assert ">Slack 연결</button>" in body


def test_app_uninstalled_stops_and_same_workspace_restores(admin: Seat) -> None:
    _connect(admin)
    admin.client.post(admin.url(PAGE), {"action": "channels", "work": "C1", "admin": "C2"})
    # 테넌트는 서명된 본문의 team 으로만 — 위조된 X-Tenant 는 보지 않는다.
    assert _event("app_uninstalled", **{"X-Tenant": "bravo"}) == 200
    body = admin.client.get(admin.url(PAGE)).content.decode()
    assert '<span class="sc-badge sc-badge--warning">다시 연결 필요</span>' in body
    assert "# 주문-접수" in body
    assert _channels(admin).work_channel_id == "C1"

    body = _connect(admin, code="code-2")
    assert '<span class="sc-badge sc-badge--success">연결됨</span>' in body
    assert SlackInstallation.objects.count() == 1
    s = _channels(admin)
    assert (s.work_channel_id, s.admin_channel_id) == ("C1", "C2")
    assert '<option value="C1" selected># 주문-접수</option>' in body


def test_tokens_revoked_then_other_workspace_needs_disconnect(admin: Seat) -> None:
    _connect(admin)
    assert _event("tokens_revoked") == 200
    body = _connect(admin, team="T0OTHER", code="code-2")
    assert "다른 워크스페이스가 연결돼 있습니다. 연결을 끊고 다시 연결하세요." in body
    assert "다시 연결 필요" in body


def test_dead_token_on_channel_list_asks_relink(admin: Seat) -> None:
    _connect(admin)
    admin.client.post(admin.url(PAGE), {"action": "channels", "work": "C1", "admin": ""})
    fake.revoke(f"xoxb-{TEAM}-code-1")
    body = admin.client.get(admin.url(PAGE)).content.decode()
    assert '<span class="sc-badge sc-badge--warning">다시 연결 필요</span>' in body
    assert "# 주문-접수" in body
    assert SlackInstallation.objects.get().status == "needs_reconnect"


def test_slack_paths_take_no_tenant_from_the_request(admin: Seat) -> None:
    """Slack 경로는 테넌트 해석기가 정하지 않는다 — 모르는 team 의 사건은 아무 일 없이 200."""
    _connect(admin)
    assert _event("app_uninstalled", team="T0NOBODY", **{"X-Tenant": "alpha"}) == 200
    assert SlackInstallation.objects.get().status == "connected"


def test_reconnect_posts_cards_for_cases_still_waiting(admin: Seat) -> None:
    """끊김 → 건 둘(하나는 웹에서 확인) → 다시 연결 → 남은 한 건만 카드(#154)."""
    _connect(admin)
    admin.client.post(admin.url(PAGE), {"action": "channels", "work": "C1", "admin": "C2"})
    assert _event("app_uninstalled") == 200
    with with_tenant(admin.tenant):
        reference.replace(json.loads(DATA.read_text()))
    admin.client.post(admin.url(), {"text": BATCH})
    with with_tenant(admin.tenant):
        first, *rest = Message.objects.order_by("position")
    assert admin.client.post(admin.url(f"m/{first.id}/"), _form(first)).status_code == 303
    with with_tenant(admin.tenant):
        assert not SlackCard.objects.exists()  # 끊긴 동안은 카드가 없다

    _connect(admin, code="code-2")
    with with_tenant(admin.tenant):
        waiting = [m.pk for m in rest if m.state == "pending"]
        first.refresh_from_db()
        assert first.state == "confirmed" and waiting
        carded = list(
            SlackCard.objects.filter(target_kind=CASE).values_list("target_id", flat=True)
        )
    assert sorted(carded) == sorted(waiting)

    _connect(admin, code="code-3")  # 다시 해도 같은 건 카드는 한 번
    with with_tenant(admin.tenant):
        assert SlackCard.objects.filter(target_kind=CASE).count() == len(waiting)


def test_revoked_says_why_and_how_many_cards_did_not_go(admin: Seat) -> None:
    _connect(admin)
    admin.client.post(admin.url(PAGE), {"action": "channels", "work": "C1", "admin": "C2"})
    assert _event("app_uninstalled") == 200
    with with_tenant(admin.tenant):
        reference.replace(json.loads(DATA.read_text()))
    admin.client.post(admin.url(), {"text": BATCH})
    body = admin.client.get(admin.url(PAGE)).content.decode()
    assert "Slack 워크스페이스에서 앱이 지워졌습니다." in body
    assert "카드가 가지 않은 확인 대기 건 3건은 다시 연결하면 보냅니다." in body
