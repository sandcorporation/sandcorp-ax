"""평가 묶음과 `eval_reading`: 판정과 멈춤만 본다. 제공자는 가짜다."""

from __future__ import annotations

import io
import json
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from django.core.management import CommandError, call_command
from sandcorp_kit.ai.llm import LlmResponse, Usage
from sandcorp_kit.ai.models import AiRun, PromptVersion
from sandcorp_kit.ai.providers import FakeProvider
from sandcorp_kit.ai.slots import llm_provider
from sandcorp_kit.core.context import with_tenant

from accounts.testing import Seat
from intake.models import Paste
from orders import evaluation, reading
from orders.check import MANY_SPEAKERS
from orders.draft import MARK_PAST, MARK_SENDER, CustomerPick, Draft, Line, Source, Unused
from orders.models import Word

MODEL = "claude-haiku-5-5"
TAGS = {
    "지시",
    "정정",
    "규격 숫자",
    "내일",
    "여러 건",
    "하얀거 하나",
    "하얀거 셋",
    "하얀거 없음",
    "하얀거 모름",
    "후보 잘림",
    "두 거래처의 말",
    "지난 주문 어긋남",
}


def test_bundle_has_the_required_cases_and_known_codes() -> None:
    evalset = evaluation.load()
    reference = json.loads(evaluation.REFERENCE.read_text(encoding="utf-8"))
    codes = {p["code"] for p in reference["products"]} | {p.code for p in evalset.more_products}
    customers = {c["code"] for c in reference["customers"]}
    assert 60 <= len(evalset.cases) <= 120
    # holdout 예문은 holdout.json 에만 있다(비어 있을 수 있다). 있으면 아래에서 꼴·코드를 함께 본다.
    assert all("holdout" not in c for c in json.loads(evaluation.CASES.read_text("utf-8"))["cases"])
    assert len(evalset.pick([])) == sum(not c.holdout for c in evalset.cases)
    assert len(evalset.pick(["all"])) == len({c.id for c in evalset.cases}) == len(evalset.cases)
    assert {t for c in evalset.cases for t in c.tags} >= TAGS
    for case in evalset.cases:
        assert case.expect, case.id
        for expected in case.expect:
            if expected["kind"] == "other":
                continue
            assert expected["customer"] in {*customers, evaluation.ASK}, case.id
            assert "delivery" in expected, case.id
            for _said, code, _qty, _unit in expected["lines"]:
                assert code in {*codes, evaluation.ASK}, (case.id, code)
    with pytest.raises(ValueError, match="예문 없음"):
        evalset.pick(["no-such-case"])


def test_judge_separates_silent_asked_and_marked() -> None:
    expect: dict[str, Any] = {
        "kind": "order",
        "customer": "C01",
        "delivery": evaluation.ASK,
        "lines": [
            ["설탕", "P05", 2, "포"],
            ["쌀", "P01", 1, "포"],
            ["식초", "P08", 1, "통"],
            ["간장", "P07", 1, "통"],
        ],
    }
    text = "설탕 2포 쌀 1포\n식초 1통\n간장 1통"
    draft = Draft(
        kind="order",
        customer=CustomerPick(code="C02"),
        marks={"customer": MARK_SENDER},
        delivery_date="2026-12-15",  # 물어야 하는데 말없이 채웠다
        lines=[
            Line(raw="설탕", code="P05", qty=3, unit="포"),  # 수량이 말없이 틀림
            Line(raw="쌀", code=None, qty=1, unit="포"),  # 품목은 물음
            Line(raw="락스", code="P20", marks={"code": "지난 주문 12/1"}),  # 없는 품목, 표시
        ],
        unused=[Unused(2, "식초 1통", "모름"), Unused(3, "간장 1통", "인사")],
    )
    score = evaluation.Score()
    evaluation.judge(score, evaluation.Case("x", text, (expect,)), [draft])
    assert dict(score.silent) == {"배송일": 1, "수량": 1, "품목": 1}  # 「인사」에 묻힌 간장
    assert dict(score.asked) == {"품목": 2}  # 빈 쌀 코드, 쓰이지 않은 원문의 식초
    assert dict(score.marked) == {"거래처": 1, "품목": 1}
    assert dict(score.by_mark) == {MARK_SENDER: 1, MARK_PAST: 1}


def test_wrong_cells_show_what_the_ai_answered_for_that_cell() -> None:
    expect: dict[str, Any] = {
        "kind": "order",
        "customer": "C01",
        "delivery": "2026-12-15",
        "lines": [["설탕", "P05", 2, "포"]],
    }
    case = {
        "kind": "change",
        "delivery": [{"line": 2, "quote": "내일", "date": "2027-01-30"}],
        "customer": {"line": 1, "quote": "새벽상회"},
    }
    items = {
        "lines": [
            {"said": {"line": 2, "quote": "설탕"}, "code": "P05", "matches": [], "qty": {"line": 2}}
        ]
    }
    draft = Draft(
        kind="change",
        customer=CustomerPick(code="C01"),
        delivery_date="2027-01-30",
        lines=[Line(raw="설탕", code="P05", qty=3, unit="포")],
    )
    score = evaluation.Score()
    evaluation.judge(score, evaluation.Case("x", "글", (expect,)), [draft], [(case, items)])
    got = {line.split(":")[0].split()[-1]: line for line in score.wrong}
    assert '"kind": "change"' in got["종류"] and "AI 답" in got["종류"]
    assert '"quote": "내일"' in got["배송일"] and '"date": "2027-01-30"' in got["배송일"]
    assert '"qty": {"line": 2}' in got["수량"] and "AI 답" in got["수량"]
    plain = evaluation.Score()  # 답이 없으면 붙이지 않는다
    evaluation.judge(plain, evaluation.Case("x", "글", (expect,)), [draft])
    assert plain.wrong and not any("AI 답" in line for line in plain.wrong)


def test_asked_cells_show_why_and_what_the_ai_answered() -> None:
    expect: dict[str, Any] = {
        "kind": "order",
        "customer": "C01",
        "delivery": evaluation.ASK,  # 묻는 것이 맞는 칸은 목록에 없다
        "lines": [["설탕", "P05", 2, "포"], ["식초", "P08", 1, "통"]],
    }
    case = {"customer": {"line": 1, "quote": "푸른마트입니다"}}
    items = {"lines": [{"said": {"line": 2, "quote": "설탕"}, "qty": {"line": 2, "value": 2}}]}
    draft = Draft(
        kind="order",
        customer=CustomerPick(None, reason="글에 적힌 거래처가 목록에 없음"),
        lines=[Line(raw="설탕", item_reason="맞는 품목이 없음", qty=2, unit_flag="「개」 확인")],
        unused=[Unused(2, "식초 1통", "모름")],
    )
    score = evaluation.Score()
    evaluation.judge(score, evaluation.Case("x", "글", (expect,)), [draft], [(case, items)])
    got = {line.split(":")[0]: line for line in score.asks}
    assert set(got) == {
        "[x] 건1 거래처",
        "[x] 건1 「설탕」 품목",
        "[x] 건1 「설탕」 단위",
        "[x] 건1 「식초」 품목",
    }
    assert "목록에 없음 · AI 답" in got["[x] 건1 거래처"]
    assert "푸른마트입니다" in got["[x] 건1 거래처"]
    assert "맞는 품목이 없음 · AI 답" in got["[x] 건1 「설탕」 품목"]
    assert "「개」 확인" in got["[x] 건1 「설탕」 단위"]
    assert "쓰이지 않은 원문" in got["[x] 건1 「식초」 품목"]
    assert score.asked.total() == 5  # 셈에는 기대가 물음인 배송일도 든다
    out = evaluation.render(evaluation.Report("m", 1, score=score))
    assert "물은 칸:\n  [x]" in out


# ── 명령 ─────────────────────────────────────────────────────────────────────────────────


def test_holdout_is_read_from_its_own_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    held = tmp_path / "holdout.json"
    case = {"id": "held-1", "text": "글", "expect": [{"kind": "other"}]}
    for found, expected in (([], None), ([case], ["held-1"])):
        held.write_text(json.dumps({"cases": found}), encoding="utf-8")
        monkeypatch.setattr(evaluation, "HOLDOUT", held)
        evalset = evaluation.load()
        assert "held-1" not in {c.id for c in evalset.pick([])}
        if expected is None:
            with pytest.raises(ValueError, match="holdout 에 예문이 없다"):
                evalset.pick(["holdout"])
        else:
            assert [c.id for c in evalset.pick(["holdout"])] == expected


def test_judge_counts_a_held_merged_case_as_asked() -> None:
    """건 수가 모자라도 섞였다고 막은 건은 물음, 막지 않았으면 말없이 틀림이다."""
    lines = [["쌀", "P01", 2, "포"]], [["설탕", "P05", 1, "포"]]
    case = evaluation.Case(
        "x",
        "쌀 2포\n설탕 1포",
        tuple(
            {"kind": "order", "customer": c, "delivery": "2026-12-15", "lines": found}
            for c, found in zip(("C01", "C02"), lines, strict=True)
        ),
    )
    for reason, silent in ((MANY_SPEAKERS, 0), ("", 1)):
        draft = Draft(
            original=case.text,
            customer=CustomerPick(None if reason else "C01", reason=reason),
            date="2026-12-14",
            delivery_date="2026-12-15",
            lines=[Line(raw="쌀", code=None), Line(raw="설탕", code=None)][: 2 if reason else 1],
        )
        score = evaluation.Score()
        evaluation.judge(score, case, [draft])
        assert (score.silent["건"] + score.silent["품목"], score.asked["건"]) == (
            silent,
            int(bool(reason)),
        )


def test_judge_takes_two_orders_or_one_that_asks_the_quantity() -> None:
    """두 사람이 더 달라는 말인지 고치는 말인지 모르는 글: 두 건이거나, 한 건이면 수량을 묻는다."""
    [case] = evaluation.load().pick(["people-tags-add"])

    def judged(*found: list[float | None]) -> evaluation.Score:
        drafts = [
            Draft(
                original=case.text,
                customer=CustomerPick("C01"),
                date="2026-12-14",
                delivery_date="2026-12-15",
                lines=[Line(raw="하얀거", code="W01", qty=qty, unit="박스") for qty in qtys],
            )
            for qtys in found
        ]
        score = evaluation.Score()
        evaluation.judge(score, case, drafts)
        return score

    for right in (judged([5], [3]), judged([None])):
        assert not right.silent
        assert not right.asks
    for filled in (5, 3):
        assert dict(judged([filled]).silent) == {"수량": 1}


def test_judge_counts_a_case_the_app_would_stop_as_asked() -> None:
    """빠진 건일 수 있다고 앱이 세우는 글의 모자란 건은 물음, 아니면 말없이 틀림이다."""
    expect: tuple[dict[str, object], ...] = tuple(
        {"kind": "order", "customer": c, "delivery": "2026-12-15", "lines": []}
        for c in ("C01", "C02")
    )
    for second, stopped in (("[박사장] 설탕 1포", 1), ("설탕 1포", 0)):
        case = evaluation.Case("x", f"[김사장] 쌀 2포\n{second}", expect)
        draft = Draft(
            original=case.text,
            customer=CustomerPick("C01"),
            date="2026-12-14",
            delivery_date="2026-12-15",
            span=[1, 1],
            evidence={"sender": [Source(1, "김사장")]},
        )
        score = evaluation.Score()
        evaluation.judge(score, case, [draft])
        assert (score.asked["건"], score.silent["건"]) == (stopped, 1 - stopped)


def _answer(data: object) -> LlmResponse:
    return LlmResponse(
        text=json.dumps(data, ensure_ascii=False),
        usage=Usage(input=40, output=10),
        model="m",
        json=data,  # type: ignore[arg-type]
    )


def _tomorrow() -> Iterator[LlmResponse]:
    """예문 `day-tomorrow` 의 건 답과 품목 답."""
    yield _answer(
        {
            "cases": [
                {
                    "first": 1,
                    "last": 2,
                    "kind": "order",
                    "customer": {"line": 1, "quote": "한빛분식", "code": "C04"},
                    "delivery": [{"line": 2, "quote": "내일", "date": "2026-12-15"}],
                }
            ]
        }
    )
    yield _answer(
        {
            "lines": [
                {
                    "said": {"line": 2, "quote": "고춧가루"},
                    "code": "P10",
                    "matches": ["P10"],
                    "qty": {"line": 2, "quote": "10봉", "value": 10},
                    "unit": {"line": 2, "quote": "봉", "value": "봉"},
                }
            ]
        }
    )


def _demo(seat: Seat) -> str:
    seat.tenant.settings = {"demo": True}
    seat.tenant.save(update_fields=["settings"])
    return seat.tenant.slug


def _run(slug: str, fake: FakeProvider, *cases: str, rules: str = "") -> str:
    out = io.StringIO()
    with llm_provider.override({"fake": fake}):
        call_command("eval_reading", slug, MODEL, *cases, stdin=io.StringIO(rules), stdout=out)
    return out.getvalue()


def test_command_stops_before_calling(
    two_tenants: tuple[Seat, Seat], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plain, demo = two_tenants
    fake = FakeProvider()
    with pytest.raises(CommandError, match="시연 테넌트가 아니다"):
        _run(plain.tenant.slug, fake)
    slug = _demo(demo)
    held = tmp_path / "holdout.json"
    held.write_text('{"cases": []}', encoding="utf-8")
    monkeypatch.setattr(evaluation, "HOLDOUT", held)
    with pytest.raises(CommandError, match="holdout 에 예문이 없다"):
        _run(slug, fake, "holdout")
    with pytest.raises(CommandError, match="거래처 · 품목 · 단어지도"):
        _run(slug, fake)
    call_command("load_reference", slug, str(evaluation.REFERENCE))
    with pytest.raises(CommandError, match="칸의 글만"):
        _run(slug, fake, rules='{"once": "x"}')
    with with_tenant(demo.tenant):
        Word.objects.filter(deleted=False, source=Word.Source.AI).update(deleted=True)
    with pytest.raises(CommandError, match="단어지도이"):
        _run(slug, fake)
    assert fake.requests == []


def test_command_judges_and_stops_at_the_cost_cap(
    two_tenants: tuple[Seat, Seat], monkeypatch: pytest.MonkeyPatch
) -> None:
    seat = two_tenants[0]
    slug = _demo(seat)
    call_command("load_reference", slug, str(evaluation.REFERENCE))
    with with_tenant(seat.tenant):
        words = list(Word.objects.order_by("pk").values())
    # 가짜 호출 하나는 $0.00005 다. 다음 호출의 최대 비용을 더해 세 번째부터 2달러를 넘게 한다.
    monkeypatch.setattr(reading, "_ceiling", lambda *args: Decimal("1.99992"))
    fake = FakeProvider().script(*_tomorrow(), *_tomorrow())

    out = _run(slug, fake, "day-tomorrow", "day-after", rules='{"items": "새 품목 규칙\\n"}')

    assert len(fake.requests) == 2 and "새 품목 규칙" in fake.requests[1].system
    assert "예문 1/2" in out and "멈춤: 비용 상한 $2" in out
    for name in ("종류", "거래처", "배송일", "품목", "수량", "단위"):
        assert f"  {name}: 1 · 0 · 0 · 0" in out
    assert "말없이 틀림: 0" in out and "묻는 비율: 0.0%" in out
    assert "비용: 합 $0.0001 · 글 하나 $0.000100" in out and "시간: 글 하나" in out
    assert "test-only" not in out and "api_key" not in out.lower()
    with with_tenant(seat.tenant):
        assert list(Word.objects.order_by("pk").values()) == words
        assert not Paste.objects.exists()
        assert set(AiRun.objects.values_list("purpose", flat=True)) == {f"orders.eval.{MODEL}"}
    used = set(PromptVersion.objects.values_list("key", flat=True))
    assert used and all(".eval." in key for key in used), used


def test_read_failure_shows_the_check_the_place_and_the_part(
    two_tenants: tuple[Seat, Seat],
) -> None:
    seat = two_tenants[0]
    slug = _demo(seat)
    call_command("load_reference", slug, str(evaluation.REFERENCE))
    bad = {"cases": [{"first": "1", "last": 2, "kind": "order"}]}
    out = _run(slug, FakeProvider().script(_answer(bad)), "day-tomorrow")
    assert "읽기 실패:" in out
    assert f'{reading.BAD_SHAPE} — 자료형이 다름 · cases[0].first · "1"' in out
