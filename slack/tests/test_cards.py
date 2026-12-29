"""확인 필요 건 카드 넣기·지금 상태로 갱신 — kit 가짜 Slack 으로(시나리오 4·9·10, #80).

카드는 게시·다시 그리기 때 그 건의 지금 상태로 그린다. 게시 전 갱신·엇갈린 갱신에도 마지막
카드가 지금 상태다. 2시간 지난 카드 알림은 보내지 않고 버린 수로만 남는다(dead 아님).
"""

from __future__ import annotations

import json
from collections.abc import Generator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from django.db import transaction
from sandcorp_kit.ai.providers import FakeProvider
from sandcorp_kit.ai.slots import llm_provider
from sandcorp_kit.core import worker
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import Transient
from sandcorp_kit.core.models import Outbox
from sandcorp_kit.slack import drawing, fake, interaction, posting, service
from sandcorp_kit.slack.models import SlackCard

from accounts.testing import Seat, seat
from connector import writes
from connector.models import Job, Write
from intake import flows, services, slack_cases
from intake import slack_expiry as expiry
from intake.models import FlowDef, FlowSettings, Message, Paste
from orders import reference
from orders.tests.test_intake_read import _answer, _case, _line, _quote
from slack import cards
from slack.cards import CASE, WRITE
from slack.models import SlackChannels

pytestmark = pytest.mark.usefixtures("recorded_drafts")

DATA = Path(__file__).parents[2] / "orders" / "tests" / "data" / "reference.json"
T0 = datetime(2026, 4, 14, 0, 0, tzinfo=UTC)
TOKEN = "xoxb-T0ALPHA"
WORK = "C0WORK"
# 둘 다 빈 칸 없이 확인된다(AI 에 물을 것 없음).
BATCH = (
    "--------------- 2026년 4월 14일 화요일 ---------------\n"
    "[선우길] [오전 5:50] 상토 삼십포\n"
    "[반영순] [오전 7:02] 진딧물약 세병 오늘 꼭"
)


@pytest.fixture(autouse=True)
def _fake() -> Generator[None]:
    fake.reset()
    yield
    fake.reset()


@pytest.fixture
def a(db: None) -> Seat:
    s = seat("alpha")
    fake.workspace(TOKEN, "T0ALPHA", channels=(WORK,))
    with with_tenant(s.tenant):
        reference.replace(json.loads(DATA.read_text()))
        service.store_installation(s.tenant, team_id="T0ALPHA", bot_token=TOKEN)
        SlackChannels.objects.create(work_channel_id=WORK, work_channel_name="주문-접수")
    return s


def _at(minutes: float) -> FixedClock:
    return FixedClock(T0 + timedelta(minutes=minutes))


def _paste(who: Seat, text: str = BATCH, at: float = 0) -> list[Message]:
    with use_clock(_at(at)):
        assert who.client.post(who.url(), {"text": text}).status_code == 303
    with with_tenant(who.tenant):
        return list(Message.objects.order_by("paste__pasted_at", "position"))


def _work(at: float = 1) -> None:
    with use_clock(_at(at)):
        worker.run_once("test")


def _posted() -> list[fake.FakeMessage]:
    return list(fake.WORKSPACES[TOKEN].messages.values())


def _card(who: Seat, m: Message, kind: str = CASE) -> fake.FakeMessage:
    with with_tenant(who.tenant):
        card = SlackCard.objects.get(target_kind=kind, target_id=m.pk)
    return fake.WORKSPACES[TOKEN].messages[(card.channel, str(card.ts))]


def _lines(message: fake.FakeMessage) -> list[str]:
    return str(message.blocks[0]["text"]["text"]).split("\n")  # type: ignore[index]


def _buttons(message: fake.FakeMessage) -> list[str]:
    if len(message.blocks) < 2:
        return []
    elements: Any = message.blocks[1]["elements"]
    return [str(e["text"]["text"]) for e in elements]


def _act(who: Seat, m: Message, action: str, at: float = 2) -> None:
    with use_clock(_at(at)):
        r = who.client.post(who.url(f"m/{m.id}/"), {"action": action})
    assert r.status_code == 303


def test_new_case_gets_one_card_in_work_channel(a: Seat) -> None:
    first, second = _paste(a)
    assert fake.CALLS == []  # 요청은 줄만 쌓는다
    _work()
    posted = _posted()
    assert len(posted) == 2
    card = _card(a, first)
    assert _lines(card) == [
        "*선우길*",
        "주문",
        "원예용 상토 30포",
        "배송일 4/15",
        "확인 필요",
        "받은 시각 04-14 09:00",
    ]
    assert _buttons(card) == ["확인", "넘길 일로 보류", "웹에서 열기"]
    url = card.blocks[1]["elements"][2]["url"]  # type: ignore[index]
    assert url == f"https://ax.example.test/t/alpha/w/orders/?m={first.pk}"  # 주문 건은 주문 확인함
    _work(2)  # 다시 돌아도 카드는 그대로
    assert len(_posted()) == 2
    with with_tenant(a.tenant):
        assert SlackCard.objects.filter(target_kind=CASE).count() == 2
        assert {c.target_id for c in SlackCard.objects.all()} == {first.pk, second.pk}


def test_mail_case_card_links_to_its_flow_inbox_and_shows_flow_and_subject(a: Seat) -> None:
    """문의(메일 업무) 건 카드: 업무 이름·메일 제목 줄, [웹에서 채우기]·[웹에서 열기]는 그 업무
    확인함의 그 건(#173 — 주문 확인함으로 가던 것)."""
    with with_tenant(a.tenant):
        FlowDef.objects.create(
            key="inquiry",
            name="문의 응대",
            source="mail",
            target="mail_reply",
            fields=[{"id": "f1", "name": "답장 초안", "type": "long"}],
        )
        paste = services.receive_paste(
            "배송 문의\n\n언제 와요?",
            None,
            flows.find("inquiry"),
            source=Paste.Source.MAIL,
            extra={"sender": "김고객", "subject": "배송 문의"},
        )
        m = paste.messages.get()
        view = cards.render_case(a.tenant, m.pk)
    text = str(view.blocks[0]["text"]["text"])  # type: ignore[index]
    assert text.split("\n")[1] == "문의 응대 · 배송 문의"
    elements: Any = view.blocks[1]["elements"]
    links = {e["text"]["text"]: e["url"] for e in elements if "url" in e}
    there = f"https://ax.example.test/t/alpha/w/inquiry/?m={m.pk}"
    assert links == {"웹에서 채우기": there, "웹에서 열기": there}
    page = a.client.get(there.removeprefix("https://ax.example.test")).content.decode()
    opened = f'href="/t/alpha/w/inquiry/?m={m.pk}&amp;from=list" aria-current="true"'
    assert opened in page  # 문의 확인함에서 그 건이 열렸다


def test_blank_field_card_offers_fill_on_web(a: Seat) -> None:
    with with_tenant(a.tenant):
        FlowSettings.objects.create(flow="orders", ai_enabled=False)
    _paste(a, "점적 4롤")  # 보낸 사람 없음 → 거래처 빈 칸
    _work()
    (card,) = _posted()
    lines = _lines(card)
    assert lines[0] == "*거래처 미정*"
    assert lines[-2] == "확인 필요 · 빈 칸 1(거래처)"
    assert _buttons(card) == ["웹에서 채우기", "넘길 일로 보류", "웹에서 열기"]


def test_card_waits_for_reading(a: Seat, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.undo()  # 녹화한 초안이 아니라 실제 읽기 길
    text = "--------------- 2026년 4월 14일 화요일 ---------------\n[선우길] [오전 9:00] 열포 4포"
    case = _case(1, 2, customer=_quote(2, "선우길", code="C007"))
    items = {"lines": [_line(2, "열포", "F01", "4포", 4)]}
    fake_ai = FakeProvider().script(_answer({"cases": [case]}), _answer(items))
    with llm_provider.override({"fake": fake_ai}):
        _paste(a, text)
        with with_tenant(a.tenant):
            assert not SlackCard.objects.exists()  # 읽기가 끝나기 전엔 카드 줄도 없다
        for at in (1, 2, 3):  # 건 읽기 → 품목 읽기 → 카드 게시
            _work(at)
    (card,) = _posted()
    with with_tenant(a.tenant):
        assert Message.objects.get().reading == "read"
    assert _lines(card)[0] != "*거래처 미정*"


def test_web_hold_skip_restore_redraw_card(a: Seat) -> None:
    first, _ = _paste(a)
    _work()
    _act(a, first, "hold")
    _work(3)
    held = _card(a, first)
    assert _lines(held)[-2] == "보류 · owner · 04-14 09:02"
    assert _buttons(held) == ["확인", "웹에서 열기"]
    _act(a, first, "skip", at=4)
    _work(5)
    assert _lines(_card(a, first))[-2].startswith("버림 · ")
    assert _buttons(_card(a, first)) == []
    _act(a, first, "restore", at=6)
    _work(7)
    assert _lines(_card(a, first))[-2] == "확인 필요"  # 되살림은 4의 꼴로
    assert _buttons(_card(a, first)) == ["확인", "넘길 일로 보류", "웹에서 열기"]
    assert len(_posted()) == 2  # 새 카드 없이 같은 카드를 고쳤다


# 처리 종류 → (카드 줄의 종류, 첫 단추). 변경·취소는 원래 주문을 고르기 전이라 웹에서 채운다.
@pytest.mark.parametrize(
    ("kind", "label", "first"),
    [
        ("other", "주문 아님", "주문 아님"),
        ("inquiry", "기존 주문 확인 요청", "주문 아님"),
        ("change", "기존 주문 변경", "웹에서 채우기"),
        ("cancel", "기존 주문 취소", "웹에서 채우기"),
    ],
)
def test_not_an_order_card_shows_kind_and_web_ok_label(
    a: Seat, kind: str, label: str, first: str
) -> None:
    m, _ = _paste(a)
    with with_tenant(a.tenant):
        Message.objects.filter(pk=m.pk).update(draft={**m.draft, "kind": kind})
    _work()
    card = _card(a, m)
    assert _lines(card)[:3] == ["*선우길*", "주문", label]
    assert _buttons(card) == [first, "넘길 일로 보류", "웹에서 열기"]


def test_update_before_post_is_drawn_by_post(a: Seat) -> None:
    first, _ = _paste(a)
    _act(a, first, "hold", at=0.5)  # 게시 전에 보류
    _work()
    _work(2)
    card = _card(a, first)
    assert _lines(card)[-2].startswith("보류")
    assert _buttons(card) == ["확인", "웹에서 열기"]


def test_crossed_updates_end_in_current_state(a: Seat) -> None:
    first, _ = _paste(a)
    _work()
    _act(a, first, "hold")
    _act(a, first, "skip", at=3)
    with with_tenant(a.tenant), use_clock(_at(4)):
        card = SlackCard.objects.get(target_id=first.pk)
        assert card.draw_seq == 2
        drawing.draw({"card_id": card.pk, "seq": 2})  # 늦게 쌓인 것이 먼저 끝나고
        drawing.draw({"card_id": card.pk, "seq": 1})  # 옛 것은 덮지 않는다
    assert _lines(_card(a, first))[-2].startswith("버림")
    _work(5)
    assert _lines(_card(a, first))[-2].startswith("버림")


def _write_result(who: Seat, m: Message, status: str, result: dict[str, Any]) -> None:
    with with_tenant(who.tenant), use_clock(_at(3)), transaction.atomic():
        write = Write.objects.get(message_id=m.pk)
        Job.objects.filter(pk=write.job_id).update(status=status, result=result)
        writes.follow(Job.objects.get(pk=write.job_id))


def _confirm(who: Seat, m: Message) -> None:
    with with_tenant(who.tenant):
        d = Message.objects.get(pk=m.pk).draft
    data: dict[str, Any] = {
        "kind": d["kind"],
        "customer": d["customer"]["code"] or "",
        "lines": str(len(d["lines"])),
        "delivery_date": d["delivery_date"],
        "note": d["note"],
    }
    for i, line in enumerate(d["lines"]):
        data[f"code-{i}"] = line["code"] or ""
        data[f"qty-{i}"] = "" if line["qty"] is None else str(line["qty"])
        data[f"unit-{i}"] = line["unit"] or ""
    with with_tenant(who.tenant):
        data["draft-version"] = flows.version(Message.objects.get(pk=m.pk))
    with use_clock(_at(2)):
        assert who.client.post(who.url(f"m/{m.id}/"), data).status_code == 303


def test_excel_write_failure_card_and_resolution(a: Seat) -> None:
    first, _ = _paste(a)
    _work()
    _confirm(a, first)
    _work(2.5)
    assert _lines(_card(a, first))[-2].startswith("확인됨 · ")
    assert len(_posted()) == 2  # 쓰기가 아직 문제없으면 쓰기 카드는 없다
    _write_result(a, first, Job.Status.FAILED, {"error": "파일이 열려 있습니다"})
    _work(4)
    write_card = _posted()[2]
    (line,) = _lines(write_card)
    assert line.startswith("엑셀 쓰기 실패: 1번 ")
    assert line.endswith(" · 파일이 열려 있습니다")
    assert _buttons(write_card) == ["웹에서 열기"]
    assert write_card.blocks[1]["elements"][0]["url"] == "https://ax.example.test/t/alpha/writes/"  # type: ignore[index]
    with use_clock(_at(5)):
        r = a.client.post(a.url(f"m/{first.id}/"), {"action": "manual", "sure": "1"})
    assert r.status_code == 303
    _work(6)
    assert _lines(_posted()[2])[0].endswith(" · 해결됨")
    assert len(_posted()) == 3
    with with_tenant(a.tenant):
        assert SlackCard.objects.filter(target_kind=WRITE).count() == 1


def test_failed_reply_write_is_not_drawn_as_excel_card(a: Seat) -> None:
    _, second = _paste(a)
    _work()
    with with_tenant(a.tenant):
        Write.objects.create(
            message=second, target=Write.Target.MAIL_REPLY, status=Write.Status.FAILED
        )
        assert slack_cases.write_shape(second) is None
        with use_clock(_at(3)):
            cards.refresh(second)
    _work(4)
    with with_tenant(a.tenant):
        assert not SlackCard.objects.filter(target_kind=WRITE).exists()


def test_excel_mismatch_card(a: Seat) -> None:
    first, _ = _paste(a)
    _work()
    _confirm(a, first)
    _write_result(a, first, Job.Status.MISMATCH, {"missing": ["S99"]})
    _work(4)
    (line,) = _lines(_posted()[2])
    assert line.endswith(" · 엑셀에서 줄을 찾지 못해 쓰지 않았습니다.")
    assert line.startswith("엑셀 불일치: 1번 ")


def test_card_older_than_two_hours_is_dropped_not_dead(a: Seat) -> None:
    _paste(a, BATCH.split("\n[반영순]")[0])
    fake.WORKSPACES[TOKEN].fail.extend([Transient("ratelimited")] * 5)
    for minute in (1, 3, 9, 25, 86):  # kit 간격표 1·5·15·60·180 분 — 다섯 번 실패
        _work(minute)
    assert _posted() == []
    with with_tenant(a.tenant):
        row = Outbox.objects.get(topic=posting.TOPIC_POST)
        assert row.status == Outbox.Status.PENDING  # 다음 시도는 2시간 뒤
    _work(86 + 181)
    assert _posted() == []  # 2시간 지난 알림은 보내지 않는다
    with with_tenant(a.tenant):
        row.refresh_from_db()
        assert row.status == Outbox.Status.DONE
        assert row.last_error == "card_expired"
        assert expiry.dropped(T0) == 1
        message = Message.objects.get()
    # 버린 카드는 갱신이 와도 다시 그리지 않는다
    _act(a, message, "hold", at=300)
    with with_tenant(a.tenant):
        assert not Outbox.objects.filter(topic=interaction.TOPIC_DRAW).exists()


def test_no_channel_or_connection_means_no_card(a: Seat) -> None:
    with with_tenant(a.tenant):
        SlackChannels.objects.update(work_channel_id="")
    _paste(a)
    with with_tenant(a.tenant):
        assert not SlackCard.objects.exists()
    other = seat("bravo")
    with with_tenant(other.tenant):
        reference.replace(json.loads(DATA.read_text()))
    _paste(other)
    with with_tenant(other.tenant):
        assert not SlackCard.objects.exists()


def test_backlog_sends_recent_twenty_and_one_more_card(a: Seat) -> None:
    """다시 연결 뒤 밀린 건이 20 을 넘으면 최근 20장 + 「외 M건은 웹에서」 하나(#154)."""
    with with_tenant(a.tenant):
        SlackChannels.objects.update(work_channel_id="")  # 끊긴 동안처럼 카드 없이 쌓인다
    who = ("선우길", "반영순")  # 같은 사람이 잇달아 쓰면 한 건이 된다
    lines = "\n".join(f"[{who[i % 2]}] [오전 5:{i:02d}] 상토 삼십포" for i in range(23))
    old = _paste(a, BATCH.split("\n")[0] + "\n" + "[반영순] [오전 4:00] 진딧물약 세병", at=0)
    stale = old[0]
    messages = _paste(a, BATCH.split("\n")[0] + "\n" + lines, at=60 * 24 * 31)
    with with_tenant(a.tenant):
        SlackChannels.objects.update(work_channel_id=WORK)
        with use_clock(_at(60 * 24 * 31 + 1)):
            assert cards.post_backlog() == 20
        carded = set(SlackCard.objects.filter(target_kind=CASE).values_list("target_id", flat=True))
        (more,) = SlackCard.objects.filter(target_kind=cards.BACKLOG)
    fresh = [m.pk for m in messages if m.pk != stale.pk]
    assert carded == set(fresh[-20:])  # 30일 지난 건은 넣지 않는다
    with with_tenant(a.tenant):
        assert Outbox.objects.filter(topic=posting.TOPIC_POST).count() == 21  # 기존 게시 길
        view = cards.render_backlog(a.tenant, more.target_id)
    blocks: Any = view.blocks
    assert blocks[0]["text"]["text"] == "확인 필요 외 3건은 웹에서"
    assert blocks[1]["elements"][0]["url"].endswith("/t/alpha/")
