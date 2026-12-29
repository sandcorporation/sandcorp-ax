"""Slack 카드 모양(순수 함수)과 상태 × 단추 전이표(#77). DB·네트워크 없음."""

from dataclasses import replace
from datetime import UTC, datetime

import pytest

from accounts.money import LIMIT_STOPS
from intake import slack_card as sc
from intake.slack_card import Button, Case, Shape

RECEIVED = datetime(2026, 4, 13, 20, 50, tzinfo=UTC)  # 서울 04-14 05:50
DECIDED = datetime(2026, 4, 14, 0, 5, tzinfo=UTC)  # 서울 04-14 09:05
ITEMS = ("상토 30포", "진딧물약 3병", "비닐 2롤", "끈 1타", "장갑 5켤레")
CASE = Case(state="pending", customer="선우농원", items=ITEMS[:2], received_at=RECEIVED)
BANNED = ("넘길 일로 갔습니다", "한도 값은 운영사가 바꿉니다", "파일을 닫으면 다시 씁니다")


def test_new_card_has_customer_items_state_and_received_time() -> None:
    card = sc.case_card(CASE)
    assert card.lines == (
        "*선우농원*",
        "상토 30포",
        "진딧물약 3병",
        "확인 필요",
        "받은 시각 04-14 05:50",
    )
    assert card.buttons == ("confirm", "hold", "open")


def test_items_show_first_three_and_the_rest_count() -> None:
    card = sc.case_card(replace(CASE, items=ITEMS))
    assert card.lines[1:5] == ("상토 30포", "진딧물약 3병", "비닐 2롤", "외 2")


def test_no_customer_is_undecided() -> None:
    assert sc.case_card(replace(CASE, customer="")).lines[0] == "*거래처 미정*"


def test_no_customer_shows_sender_from_text() -> None:
    """거래처를 못 찾아도 원문 보낸 사람이 있으면 함께 보인다(#161)."""
    card = sc.case_card(replace(CASE, customer="", sender="한빛농원 김사장"))
    assert card.lines[0] == "*거래처 미정 · 한빛농원 김사장*"
    assert sc.case_card(replace(CASE, sender="한빛농원 김사장")).lines[0] == f"*{CASE.customer}*"


def test_blank_or_ambiguous_fields_swap_confirm_for_fill() -> None:
    """빈 칸 수는 `Flow.missing` 에서 온다 — 애매 칸·AI 후보만 있는 칸도 빈 칸이다."""
    card = sc.case_card(replace(CASE, missing=2))
    assert "확인 필요 · 빈 칸 2" in card.lines
    assert card.buttons == ("fill", "hold", "open")
    held = sc.case_card(replace(CASE, state="held", missing=1, by="김직원", at=DECIDED))
    assert "보류 · 김직원 · 04-14 09:05 · 빈 칸 1" in held.lines
    assert held.buttons == ("fill", "open")


def test_slack_text_is_escaped() -> None:
    card = sc.case_card(replace(CASE, customer="A&B <농원>", items=("*굵게*",)))
    assert card.lines[0] == "*A&amp;B &lt;농원&gt;*"
    # 알림용 글(`status`)에도 사람 이름이 실린다 — 이름은 로그인 제공자에서 온다(#408)
    held = sc.case_card(replace(CASE, state="held", by="<!channel>", at=DECIDED))
    assert held.status == "보류 · &lt;!channel&gt; · 04-14 09:05"


H: Button = "hold"
C: Button = "confirm"
N, B = 0, 2  # 빈 칸 없음 · 있음
# (상태, 빈 칸, 단추) → (할 일, 본인에게 보일 말, 뒤 카드 상태 줄, 뒤 카드 단추)
TABLE: dict[tuple[str, int, Button], tuple[str, str, str, tuple[str, ...]]] = {
    ("pending", N, C): ("confirm", "", "확인됨 · 나 · 04-14 09:05", ()),
    ("pending", N, H): ("hold", "", "보류 · 나 · 04-14 09:05", ("confirm", "open")),
    ("pending", B, C): ("fill", "웹에서 채우세요", "확인 필요 · 빈 칸 2", ("fill", "hold", "open")),
    ("pending", B, H): ("hold", "", "보류 · 나 · 04-14 09:05 · 빈 칸 2", ("fill", "open")),
    ("held", N, C): ("confirm", "", "확인됨 · 나 · 04-14 09:05", ()),
    ("held", N, H): ("already", "", "이미 보류(김직원) · 04-14 08:00", ("confirm", "open")),
    ("held", B, C): (
        "fill",
        "웹에서 채우세요",
        "보류 · 김직원 · 04-14 08:00 · 빈 칸 2",
        ("fill", "open"),
    ),
    ("held", B, H): ("already", "", "이미 보류(김직원) · 04-14 08:00", ("fill", "open")),
    ("confirmed", N, C): ("already", "", "이미 확인됨(김직원) · 04-14 08:00", ()),
    ("confirmed", N, H): ("already", "", "이미 확인됨(김직원) · 04-14 08:00", ()),
    ("skipped", N, C): ("already", "", "이미 버림(김직원) · 04-14 08:00", ()),
    ("skipped", N, H): ("already", "", "이미 버림(김직원) · 04-14 08:00", ()),
}


def test_state_by_button_table() -> None:
    earlier = datetime(2026, 4, 13, 23, 0, tzinfo=UTC)  # 서울 08:00
    for (state, missing, button), (effect, reply, status, buttons) in TABLE.items():
        by = "" if state == "pending" else "김직원"
        case = replace(CASE, state=state, missing=missing, by=by, at=None if not by else earlier)
        step = sc.press(case, button, by="나", at=DECIDED)
        got = (step.effect, step.reply, sc.status_line(step.card), step.card.buttons)
        assert got == (effect, reply, status, buttons), (state, missing, button)


def test_decided_cards_have_no_buttons_and_restore_goes_back_to_new() -> None:
    for state, word in (("confirmed", "확인됨"), ("skipped", "버림")):
        card = sc.case_card(replace(CASE, state=state, by="김직원", at=DECIDED))
        assert f"{word} · 김직원 · 04-14 09:05" in card.lines
        assert card.buttons == ()
    restored = replace(CASE, state="pending", by="", at=None)  # 되살림 = 새 건 꼴
    assert sc.case_card(restored) == sc.case_card(CASE)


# 처리 종류 → (카드 줄의 종류, 확인 단추 글) — 웹 `OrderFlow.ok_label`·`kinds` 와 같은 값.
SPECIAL = {
    "other": ("주문 아님", "주문 아님"),
    "change": ("기존 주문 변경", "원래 주문에 적용"),
    "cancel": ("기존 주문 취소", "원래 주문 취소"),
    "inquiry": ("기존 주문 확인 요청", "주문 아님"),
}


@pytest.mark.parametrize("kind", SPECIAL)
def test_not_an_order_card_shows_kind_and_web_ok_label(kind: str) -> None:
    label, ok = SPECIAL[kind]
    case = replace(CASE, kind=label, ok_label=ok)
    card = sc.case_card(case)
    assert card.lines[:2] == ("*선우농원*", label)
    blocks = sc.blocks(card, case_id="01ABC", web_url="https://example.test/")
    assert [a["text"]["text"] for a in blocks[1]["elements"]] == [
        ok,
        "넘길 일로 보류",
        "웹에서 열기",
    ]
    done = sc.press(case, "confirm", by="나", at=DECIDED).card
    assert done.lines[1] == label
    assert sc.status_line(done) == f"확인됨({ok}) · 나 · 04-14 09:05"
    assert sc.status_line(sc.case_card(replace(case, state="held", by="나", at=DECIDED))) == (
        "보류 · 나 · 04-14 09:05"
    )


def test_order_card_ignores_kind_label() -> None:
    card = sc.case_card(replace(CASE, kind="새 주문"))  # 단추 글이 「확인」이면 보통 카드
    assert card == sc.case_card(CASE)


def test_write_problem_card_then_resolved() -> None:
    failed = sc.write_card("선우농원 · 상토 30포", "failed", "파일이 열려 있음")
    assert failed.lines == ("엑셀 쓰기 실패: 선우농원 · 상토 30포 · 파일이 열려 있음",)
    assert failed.buttons == ("open",)
    mismatch = sc.write_card("선우농원", "mismatch", "줄이 바뀜")
    assert mismatch.lines == ("엑셀 불일치: 선우농원 · 줄이 바뀜",)
    done = sc.write_card("선우농원", "failed", "파일이 열려 있음", resolved=True)
    assert done.lines == ("엑셀 쓰기 실패: 선우농원 · 해결됨",)
    assert done.buttons == ("open",)


def test_ai_limit_cards() -> None:
    near = sc.limit_card(80, "2026-04", cost="$24.00", limit="$30.00")
    assert near.lines == (
        "월 AI 사용 80% · 2026-04",
        "이번 달 AI 비용 $24.00 · 한도 $30.00. " + sc.LIMIT_NEAR,
    )
    assert near.status == "월 AI 사용 80% · 2026-04"
    over = sc.limit_card(100, "2026-04", cost="$30.10", limit="$30.00")
    assert over.lines == ("월 AI 한도를 넘었습니다 · 2026-04", LIMIT_STOPS)
    assert near.buttons == over.buttons == ("open",)
    blocks = sc.blocks(over, case_id="", web_url="https://example.test/t/a/members/")
    (button,) = blocks[1]["elements"]
    assert button["text"]["text"] == "웹에서 열기"
    assert button["url"] == "https://example.test/t/a/members/"


def test_backlog_card() -> None:
    card = sc.backlog_card(3)
    assert (card.lines, card.buttons) == (("확인 필요 외 3건은 웹에서",), ("open",))


def _every_card() -> list[Shape]:
    cards = [sc.limit_card(p, "2026-04", cost="$1.00", limit="$2.00") for p in (80, 100)]
    cards.append(sc.backlog_card(3))
    for kind in ("failed", "mismatch"):
        cards += [sc.write_card("x", kind, "y"), sc.write_card("x", kind, "y", resolved=True)]
    for state, missing, button in TABLE:
        case = replace(CASE, state=state, missing=missing, by="김직원", at=DECIDED)
        cards += [sc.case_card(case), sc.press(case, button, by="나", at=DECIDED).card]
    return cards


def test_no_card_says_the_dropped_phrases() -> None:
    for card in _every_card():
        text = "\n".join(card.lines)
        assert not any(b in text for b in BANNED), text


def test_blocks_are_slack_section_and_actions() -> None:
    card = sc.case_card(replace(CASE, missing=1))
    blocks = sc.blocks(card, case_id="01ABC", web_url="https://example.test/m/01ABC/")
    assert blocks[0] == {
        "type": "section",
        "text": {"type": "mrkdwn", "text": "\n".join(card.lines)},
    }
    actions = blocks[1]["elements"]
    assert [a["text"]["text"] for a in actions] == [
        "웹에서 채우기",
        "넘길 일로 보류",
        "웹에서 열기",
    ]
    assert actions[0]["url"] == "https://example.test/m/01ABC/"
    assert actions[1] == {
        "type": "button",
        "action_id": "ax:hold",
        "value": "01ABC",
        "text": {"type": "plain_text", "text": "넘길 일로 보류"},
    }


@pytest.mark.parametrize(("delivery", "line"), [("4/17", "배송일 4/17"), ("", "배송일 미정")])
def test_delivery_line_under_items(delivery: str, line: str) -> None:
    """배송일이 있으면 그 날짜, 없으면 「배송일 미정」(#164). 갱신 카드도 같은 줄."""
    case = replace(CASE, delivery=delivery)
    assert sc.case_card(case).lines[3] == line
    held = sc.press(case, "hold", by="배성호", at=DECIDED).card
    assert held.lines[3] == line
    assert sc.already_card(replace(case, state="confirmed")).lines[3] == line


def test_no_delivery_line_for_flows_without_dates() -> None:
    assert not any(ln.startswith("배송일") for ln in sc.case_card(CASE).lines)


def test_blank_status_names_the_blank_fields() -> None:
    card = sc.case_card(replace(CASE, missing=2, missing_names=("거래처", "1줄 수량")))
    assert sc.status_line(card) == "확인 필요 · 빈 칸 2(거래처·1줄 수량)"
    assert sc.status_line(sc.case_card(replace(CASE, missing=1))) == "확인 필요 · 빈 칸 1"
