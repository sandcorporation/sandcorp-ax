"""「흐름 설정」 Slack 칸: 미연결·연결됨·다시 연결 필요, 채널 0개·목록 못 읽음(#78)."""

from __future__ import annotations

from collections.abc import Generator

import pytest
from sandcorp_kit.core.context import with_tenant

from accounts.testing import Seat, seat
from intake import slack_link
from intake.slack_link import Channel
from intake.tests.slack_fake import CHANNELS, FakeSlack
from slack.models import SlackChannels

PAGE = "settings/flow/"


@pytest.fixture
def slack() -> Generator[FakeSlack]:
    fake = FakeSlack()
    old = slack_link.use(fake)
    yield fake
    slack_link.use(old)


@pytest.fixture
def admin(db: None) -> Seat:
    return seat("alpha", role="admin")


def _saved(who: Seat) -> SlackChannels:
    with with_tenant(who.tenant):
        return SlackChannels.current()


def _save_channels(who: Seat, work: str = "C1", admin_ch: str = "C2") -> None:
    with with_tenant(who.tenant):
        s = SlackChannels.current()
        s.work_channel_id, s.work_channel_name = work, "주문-접수"
        s.admin_channel_id, s.admin_channel_name = admin_ch, "ax-관리"
        s.save()


def test_only_flow_manage_opens_the_page(admin: Seat, slack: FakeSlack) -> None:
    staff = seat("alpha", role="staff")
    assert staff.client.get(staff.url(PAGE)).status_code == 403
    assert staff.client.post(staff.url(PAGE), {"action": "disconnect"}).status_code == 403
    assert not slack.disconnected
    assert "흐름 설정" not in staff.client.get(staff.url()).content.decode()

    body = admin.client.get(admin.url(PAGE)).content.decode()
    assert '<h1 class="sc-page-head-title">흐름 설정</h1>' in body
    assert f'href="/t/alpha/{PAGE}" title="흐름 설정" aria-current="page"' in body


def test_not_connected_shows_connect_only(admin: Seat, slack: FakeSlack) -> None:
    slack.state = "none"
    body = admin.client.get(admin.url(PAGE)).content.decode()
    assert "연결 안 됨" in body
    assert ">Slack 연결</button>" in body
    assert "업무 채널" not in body
    assert "연결 끊기" not in body

    r = admin.client.post(admin.url(PAGE), {"action": "connect"})
    assert (r.status_code, r["Location"]) == (303, "https://slack.example.test/oauth?state=s")


def test_connected_lists_channels_with_public_warning(admin: Seat, slack: FakeSlack) -> None:
    _save_channels(admin)
    body = admin.client.get(admin.url(PAGE)).content.decode()
    assert '<span class="sc-badge sc-badge--success">연결됨</span>' in body
    assert "한빛상사" in body and "hanbit-co" in body and "정하윤" in body
    assert '<label class="sc-field-label" for="ch-work">업무 채널</label>' in body
    assert '<label class="sc-field-label" for="ch-admin">관리자 채널</label>' in body
    assert '<option value="C1" selected># 주문-접수</option>' in body
    assert '<option value="C2" selected># ax-관리</option>' in body
    assert '<optgroup label="앱이 없는 채널"><option value="C3"># 물류</option>' in body
    assert "공개 채널에 올라갑니다." in body
    assert ">채널 목록 다시 읽기</button>" in body
    assert 'aria-haspopup="dialog">연결 끊기</button>' in body
    assert "되돌릴 수 없습니다." in body


def test_saving_channels_keeps_them_per_tenant(admin: Seat, slack: FakeSlack) -> None:
    r = admin.client.post(admin.url(PAGE), {"action": "channels", "work": "C1", "admin": "C2"})
    assert r.status_code == 303
    s = _saved(admin)
    assert (s.work_channel_id, s.work_channel_name) == ("C1", "주문-접수")
    assert (s.admin_channel_id, s.admin_channel_name) == ("C2", "ax-관리")
    assert "채널을 저장했습니다" in admin.client.get(admin.url(PAGE)).content.decode()

    admin.client.post(admin.url(PAGE), {"action": "channels", "work": "", "admin": "C2"})
    assert _saved(admin).work_channel_id == ""


def test_channel_without_app_is_refused(admin: Seat, slack: FakeSlack) -> None:
    r = admin.client.post(admin.url(PAGE), {"action": "channels", "work": "C3", "admin": ""})
    body = r.content.decode()
    assert r.status_code == 400
    assert "#물류 채널에 앱이 없습니다. 채널에 앱을 초대하세요." in body
    assert 'aria-invalid="true" aria-describedby="ch-work-m"' in body
    assert _saved(admin).work_channel_id == ""


def test_unknown_channel_is_refused(admin: Seat, slack: FakeSlack) -> None:
    r = admin.client.post(admin.url(PAGE), {"action": "channels", "work": "C9", "admin": ""})
    assert r.status_code == 400
    assert _saved(admin).work_channel_id == ""


def test_no_channel_with_app(admin: Seat, slack: FakeSlack) -> None:
    slack.list = [Channel("C3", "물류", app=False)]
    body = admin.client.get(admin.url(PAGE)).content.decode()
    assert body.count("앱을 초대한 채널이 없습니다.") == 2
    assert body.count(" disabled") >= 2


def test_saved_channel_stays_visible_when_no_channel_has_the_app(
    admin: Seat, slack: FakeSlack
) -> None:
    _save_channels(admin)
    slack.list = [Channel("C3", "물류", app=False)]
    body = admin.client.get(admin.url(PAGE)).content.decode()
    assert "<option selected># 주문-접수</option>" in body
    assert "/invite" in body and "「채널 목록 다시 읽기」" in body


def test_list_failure_shows_field_error_and_reread(admin: Seat, slack: FakeSlack) -> None:
    _save_channels(admin)
    slack.list = None
    body = admin.client.get(admin.url(PAGE)).content.decode()
    assert body.count("채널 목록을 읽지 못했습니다.") == 2
    assert " data-focus" not in body
    assert ">다시 읽기</button>" not in body  # 채널 칸 머리의 「채널 목록 다시 읽기」 하나뿐
    assert body.count("채널 목록 다시 읽기</button>") == 1
    assert "# 주문-접수" in body  # 저장된 채널 이름은 그대로 보인다
    r = admin.client.post(admin.url(PAGE), {"action": "channels", "work": "C1", "admin": ""})
    assert r.status_code == 400
    admin.client.post(admin.url(PAGE), {"action": "reload"})  # 또 못 읽음 → 고를 칸이 없어 칸 제목
    body = admin.client.get(admin.url(PAGE)).content.decode()
    assert 'tabindex="-1" data-focus>Slack</h2>' in body

    slack.list = list(CHANNELS)
    r = admin.client.post(admin.url(PAGE), {"action": "reload"})
    assert r.status_code == 303
    body = admin.client.get(admin.url(PAGE)).content.decode()
    assert "채널 목록을 다시 읽었습니다. 앱이 있는 채널 2개" in body
    assert 'aria-describedby="ch-work-m" data-focus>' in body  # 다시 읽기 뒤 초점은 업무 채널(#120)
    assert body.count(" data-focus") == 1


def test_revoked_keeps_channels_and_asks_relink(admin: Seat, slack: FakeSlack) -> None:
    _save_channels(admin)
    slack.state = "revoked"
    body = admin.client.get(admin.url(PAGE)).content.decode()
    assert '<span class="sc-badge sc-badge--warning">다시 연결 필요</span>' in body
    assert "Slack이 연결을 받지 않습니다." in body
    assert ">다시 연결</button>" in body
    assert "# 주문-접수" in body
    r = admin.client.post(admin.url(PAGE), {"action": "channels", "work": "", "admin": ""})
    assert r.status_code == 400
    assert _saved(admin).work_channel_id == "C1"


def test_disconnect_revokes_and_clears_channels(admin: Seat, slack: FakeSlack) -> None:
    _save_channels(admin)
    r = admin.client.post(admin.url(PAGE), {"action": "disconnect"})
    assert r.status_code == 303
    assert slack.disconnected
    s = _saved(admin)
    assert (s.work_channel_id, s.admin_channel_id) == ("", "")
    body = admin.client.get(admin.url(PAGE)).content.decode()
    assert "Slack 연결을 끊었습니다." in body
    assert 'tabindex="-1" data-focus>Slack</h2>' in body
    assert "연결 안 됨" in body


def test_channels_stay_per_tenant(admin: Seat, slack: FakeSlack) -> None:
    other = seat("bravo", role="admin")
    admin.client.post(admin.url(PAGE), {"action": "channels", "work": "C1", "admin": ""})
    assert _saved(other).work_channel_id == ""
