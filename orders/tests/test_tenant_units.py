"""품목 이름·테넌트 단가표 단위 알아보기(#285, S17). 다른 이름이 없는 단가표(DB·네트워크 없음)."""

import pytest

from orders import parser as P

OFFICE = P.reference_from_dict(
    {
        "customers": [{"code": "V01", "name": "한빛상사"}],
        "products": [
            {"code": "1001", "name": "볼펜", "unit": "EA"},
            {"code": "1002", "name": "복사지", "unit": "박스"},
            {"code": "1003", "name": "클립", "unit": "EA", "pack": {"per": 100, "piece": "pcs"}},
            {"code": "1004", "name": "서류철 A4", "unit": "권"},
            {"code": "1005", "name": "라벨지", "unit": "m"},
            {"code": "1006", "name": "스테이플러", "unit": "장"},
        ],
    }
)


def parse(text: str) -> P.Draft:
    return P.parse(OFFICE, text, sender="한빛상사", at="2026-04-14 09:00", ledger=[])


def lines(text: str) -> list[tuple[str | None, object, str | None]]:
    return [(line.code, line.qty, line.unit) for line in parse(text).lines]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("볼펜 10EA", ("1001", 10, "EA")),
        ("볼펜 10 ea", ("1001", 10, "EA")),
        ("볼펜 열 Ea 부탁해요", ("1001", 10, "EA")),
        ("복사지 3박스", ("1002", 3, "박스")),
        ("클립 200PCS", ("1003", 2, "EA")),
        ("서류철A4 3권", ("1004", 3, "권")),
    ],
)
def test_품목_이름과_단가표_단위로_주문_줄_하나(text: str, expected: tuple[str, int, str]) -> None:
    draft = parse(text)
    assert draft.kind == "order"
    assert lines(text) == [expected]
    assert not draft.lines[0].unit_flag


def test_단위_없는_수량은_단가표_단위로_채우고_표시() -> None:
    (line,) = parse("볼펜 30").lines
    assert (line.code, line.qty, line.unit) == ("1001", 30, "EA")
    assert line.unit_flag == "단위 없음 — 단가표 단위(EA)로 채움"


def test_단가표와_다른_단위는_덮어쓰지_않는다() -> None:
    (line,) = parse("복사지 10EA").lines
    assert (line.qty, line.unit) == (10, "EA")
    assert line.unit_flag == "단가표 단위는 박스 — 환산 확인"


@pytest.mark.parametrize(("text", "units"), [("라벨지 10mm", ["mm"]), ("스테이플러 사장님", [])])
def test_단위가_다른_낱말의_일부면_단위가_아니다(text: str, units: list[str]) -> None:
    """「10mm」는 단위 「m」이 아니다 — 적힌 「mm」로 남긴다(#307)."""
    assert [q.unit for q in P.find_qtys(text, OFFICE)] == units


def test_같은_이름의_품목이_둘이면_고르게_한다() -> None:
    ref = P.reference_from_dict(
        {
            "products": [
                {"code": "1", "name": "복사지", "spec": "A4", "unit": "박스"},
                {"code": "2", "name": "복사지", "spec": "A3", "unit": "박스"},
            ]
        }
    )
    pick = P.resolve_item(ref, "복사지")
    assert pick.code is None and pick.cands == ["1", "2"]


def test_장부_수량의_단위_대소문자는_같은_것으로_견준다() -> None:
    assert P.qty_keys(OFFICE, 10, "ea", "1001") == ["10"]
