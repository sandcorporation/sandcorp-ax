"""같음·새 거래처 갈래와 묶기(순수 함수)."""

import json
from datetime import date
from pathlib import Path

from orders import ai, judge, parser

REF = parser.reference_from_dict(
    json.loads((Path(__file__).parent / "data" / "reference.json").read_text())
)
TODAY = date(2026, 4, 14)


def _codes(verdict: judge.Verdict) -> list[str]:
    return [c["code"] for c in verdict.candidates]


def test_same_phone_digits_is_same() -> None:
    found = judge.judge(REF, judge.Party("새이름", "01000001007"), today=TODAY)
    assert _codes(found) == ["C007"] and found.same
    assert "C007" in found.candidates[0]["reasons"][0]


def test_same_name_needs_an_order_of_the_same_item() -> None:
    party = judge.Party("선우길 사장님")
    assert not judge.judge(REF, party, products={"M05"}, today=TODAY).same
    ordered = [judge.Ordered("C007", "M05", "2026-03-02")]
    found = judge.judge(REF, party, products={"M05"}, ordered=ordered, today=TODAY)
    assert _codes(found) == ["C007"]
    other = judge.judge(REF, party, products={"P02"}, ordered=ordered, today=TODAY)
    assert not other.same and "이름은 같지만 같은 품목 주문이 없음" in other.reasons


def test_sender_confirmed_within_90_days_is_same() -> None:
    party = judge.Party("동네 형")
    recent = [judge.Confirmed("C009", date(2026, 1, 20))]
    assert _codes(judge.judge(REF, party, history=recent, today=TODAY)) == ["C009"]
    old = [judge.Confirmed("C009", date(2026, 1, 1))]
    assert not judge.judge(REF, party, history=old, today=TODAY).same


def test_several_candidates_are_all_offered() -> None:
    found = judge.judge(REF, judge.Party("누구", "010-0000-1004"), today=TODAY)
    assert _codes(found) == ["C004", "C016"]


def test_nothing_matches_is_a_new_customer() -> None:
    found = judge.judge(REF, judge.Party("들녘농원", "010-9999-0000"), today=TODAY)
    assert not found.same
    assert found.reasons == ["전화가 장부에 없음", "이름이 장부에 없음"]


def test_bundle_by_name_and_phone_only_when_both_have_one() -> None:
    open_ = [judge.OpenProposal("a", "들녘농원", "01011112222")]
    key = judge.name_key("들녘 농원 사장님")
    assert key == judge.name_key("들녘농원")
    assert judge.bundle_into(key, "", open_) == "a"
    assert judge.bundle_into(key, "010-1111-2222", open_) == "a"
    assert judge.bundle_into(key, "010-3333-4444", open_) is None
    assert judge.bundle_into(judge.name_key("다른농원"), "", open_) is None


def test_ai_party_keeps_only_what_the_message_says() -> None:
    answer = {
        "lines": [],
        "party": {
            "name": "들녘농원",
            "phone": "010-1111-2222",
            "address": "지어낸 주소 3",
            "evidence": ["「들녘농원인데요」"],
        },
    }
    text = "들녘농원인데요 01011112222 상토 보내주세요"
    found = ai.candidates(REF, [ai.PARTY], answer, text)
    assert found == {
        "party": {
            "name": "들녘농원",
            "phone": "010-1111-2222",
            "evidence": ["「들녘농원인데요」"],
        }
    }
    assert ai.candidates(REF, [], answer, text) == {}
