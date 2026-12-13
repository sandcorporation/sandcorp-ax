"""단어지도: 두 층 찾기, 확인한 건에서 배우기, 지운 말, 옛 값 이전."""

import importlib
from typing import Any

import pytest
from django.apps import apps
from sandcorp_kit.core.context import with_tenant

from accounts.testing import Seat
from orders import reference, wordmap
from orders.models import Product, UnitMemory, VagueWord, Word
from orders.wordmap import Checked, Line, find, learn

DATA: dict[str, Any] = {
    "customers": [{"code": "C1", "name": "한들농원"}, {"code": "C2", "name": "새벽상회"}],
    "products": [
        {"code": "W1", "name": "흰 비닐", "unit": "롤", "aliases": ["하얀거"]},
        {"code": "W2", "name": "흰 끈", "unit": "타", "aliases": ["흰 거"]},
        {"code": "F1", "name": "석회고토", "unit": "포", "pack": {"per": 100, "piece": "개"}},
    ],
}


@pytest.fixture
def seats(two_tenants: tuple[Seat, Seat]) -> tuple[Seat, Seat]:
    for seat in two_tenants:
        with with_tenant(seat.tenant):
            reference.replace(DATA)
    return two_tenants


def _codes(text: str, customer: str = "", kind: str = "item") -> tuple[list[str], ...]:
    """(그 거래처 층, 전체 층, 다른 거래처 층, 들어 있기만 한 것)."""
    got = find(text, customer, kind=kind)
    return (
        [h.code for h in got.own],
        [h.code for h in got.common],
        list(got.others),
        list(got.inside),
    )


def _one(customer: str = "C1", **line: Any) -> None:  # Any: `Line` 칸마다 다름
    learn(Checked(customer, lines=(Line(**line),)))


def test_customer_layer_is_apart_from_the_common_one(seats: tuple[Seat, Seat]) -> None:
    with with_tenant(seats[0].tenant):
        _one(said="그 하얀 거", code="W2")
        assert _codes("그하얀거", "C1") == (["W2"], [], [], ["W1"])  # 띄어쓰기 무시
        assert _codes("그 하얀 거", "C2") == ([], [], ["W2"], ["W1"])  # 보기로만
        assert _codes("그 하얀 거") == ([], [], ["W2"], ["W1"])  # 거래처 모름
        assert _codes("하얀거", "C1") == ([], ["W1"], [], [])
        # 전체 층은 직원 → 단가표 → AI 에서 앞선 출처의 것만
        wordmap.suggest([("하얀거", "F1"), ("고토", "F1")])
        assert _codes("하얀거")[1] == ["W1"]
        assert [(h.code, h.source) for h in find("고토").common] == [("F1", "ai")]
        Word.objects.create(kind="item", word="하얀거", key="하얀거", code="W2", source="staff")
        assert _codes("하얀거")[1] == ["W2"]
        Product.objects.filter(code="W2").delete()  # 기준 자료에 없는 코드는 내지 않는다
        assert _codes("그 하얀 거", "C1")[0] == []
        assert _codes("하얀거")[1] == ["W1"]
    with with_tenant(seats[1].tenant):
        assert _codes("그 하얀 거", "C1") == ([], [], [], ["W1"])  # 테넌트를 넘지 않는다


# (이름, 거래처, 줄, 배우는가)
LEARN: list[tuple[str, str, dict[str, Any], bool]] = [
    ("확인한 말", "C1", {"said": "큰 비닐", "code": "W1"}, True),
    ("새 거래처 대기", "", {"said": "큰 비닐", "code": "W1"}, False),
    ("코드가 아닌 거래처", "~new", {"said": "큰 비닐", "code": "W1"}, False),
    ("근거 없는 줄", "C1", {"said": " ", "code": "W1"}, False),
    ("모르는 품목", "C1", {"said": "큰 비닐", "code": "X9"}, False),
    ("40자", "C1", {"said": "비" * 40, "code": "W1"}, True),
    ("41자", "C1", {"said": "비" * 41, "code": "W1"}, False),
    ("지난 주문 그대로", "C1", {"said": "큰 비닐", "code": "W1", "past": True}, False),
    (
        "지난 주문을 고침",
        "C1",
        {"said": "큰 비닐", "code": "W1", "past": True, "fixed": True},
        True,
    ),
    ("기준 이름 그대로", "C1", {"said": "흰비닐", "code": "W1"}, False),
    ("다른 품목의 이름", "C1", {"said": "흰 끈", "code": "W1"}, False),
    ("이름을 고침", "C1", {"said": "흰 끈", "code": "W1", "fixed": True}, True),
]


def test_learn_keeps_only_what_is_worth_it(seats: tuple[Seat, Seat]) -> None:
    with with_tenant(seats[0].tenant):
        before = Word.objects.count()
        for name, customer, line, learned in LEARN:
            _one(customer, **line)
            rows = Word.objects.filter(source="staff")
            assert [(r.customer, r.code) for r in rows] == ([("C1", "W1")] if learned else []), name
            rows.delete()
        assert Word.objects.count() == before  # 전체 층에는 넣지 않는다


def test_differently_confirmed_words_both_stay(seats: tuple[Seat, Seat]) -> None:
    with with_tenant(seats[0].tenant):
        _one(said="비닐", code="W1")
        _one(said="비닐", code="W1")
        _one(said="비닐", code="W2", fixed=True)
        assert _codes("비닐", "C1")[0] == ["W1", "W2"]
        for customer in ("C1", "C2"):
            learn(Checked(customer, "김 사장"))
        learn(Checked("C1", "새벽상회"))  # 고치지 않은 기준 이름
        assert _codes("김사장", kind="customer")[1] == ["C1", "C2"]  # 둘이면 묻는다
        assert _codes("새벽상회", kind="customer")[1] == []
        learn(Checked("C1", "새벽상회", customer_fixed=True))
        assert _codes("새벽상회", kind="customer")[1] == ["C1"]


def test_units_are_learned_per_customer_and_item(seats: tuple[Seat, Seat]) -> None:
    with with_tenant(seats[0].tenant):
        base: dict[str, Any] = {"said": "고토", "code": "F1", "unit": "포", "qty": 20}
        _one(**base, unit_said="차", qty_said=2)
        _one(**base, unit_said="개", qty_said=2000)  # 묶음 낱개는 단가표가 셈한다
        _one(**{**base, "unit": "차"}, unit_said="차", qty_said=2)  # 품목 단위로 정하지 않음
        got = find("차", "C1", kind="unit", item="F1")
        assert [(h.code, h.ratio) for h in got.own] == [("포", 10.0)]
        assert Word.objects.filter(kind="unit").count() == 1
        assert not find("차", "C2", kind="unit", item="F1").own
        _one(**{**base, "qty": 24}, unit_said="차", qty_said=2)
        assert [h.ratio for h in find("차", "C1", kind="unit", item="F1").own] == [10.0, 12.0]


def test_removed_words_stay_removed_and_the_sheet_is_followed(seats: tuple[Seat, Seat]) -> None:
    with with_tenant(seats[0].tenant):
        wordmap.suggest([("흰롤", "W1")])
        for text in ("하얀거", "흰롤"):
            wordmap.remove(find(text).common[0].id)
        reference.replace(DATA)
        wordmap.suggest([("흰롤", "W1"), ("하얀거", "W1")])
        assert not find("하얀거").common
        assert not find("흰롤").common
        products = [{**DATA["products"][1], "aliases": ["흰 줄"]}, DATA["products"][0]]
        reference.replace_part("products", products)
        assert _codes("흰줄")[1] == ["W2"]
        assert not find("흰 거").common  # 단가표에서 빠진 말
        assert not find("하얀거").common
        assert Product.objects.get(code="W2").aliases == ["흰 줄"]  # 옛 열에도 쓴다


def test_old_values_move_once(seats: tuple[Seat, Seat], capsys: pytest.CaptureFixture[str]) -> None:
    move = importlib.import_module("orders.migrations.0005_fill_words").forward
    a, _ = seats
    with with_tenant(a.tenant):
        Word.objects.all().delete()
        UnitMemory.objects.create(key="C1|F1|차", unit="포", ratio=10)
        UnitMemory.objects.create(key="C1|F1|포 반", unit="포", ratio=10.5)
        VagueWord.objects.create(pattern="흰 것|허연 것", candidates=["W1", "W2"], why="색")
        VagueWord.objects.create(pattern="파란.*약", candidates=["W1"], why="색")
        VagueWord.objects.create(pattern="그거", candidates=[], why="가리키는 말")
    move(apps, None)
    with with_tenant(a.tenant):
        first = sorted(Word.objects.values_list("kind", "word", "code", "customer", "source"))
        wordmap.remove(find("하얀거").common[0].id)
    move(apps, None)
    with with_tenant(a.tenant):
        assert (
            sorted(Word.objects.values_list("kind", "word", "code", "customer", "source")) == first
        )
        assert not find("하얀거").common
        assert first == [
            ("item", "하얀거", "W1", "", "sheet"),
            ("item", "허연 것", "W1", "", "staff"),
            ("item", "허연 것", "W2", "", "staff"),
            ("item", "흰 거", "W2", "", "sheet"),
            ("item", "흰 것", "W1", "", "staff"),
            ("item", "흰 것", "W2", "", "staff"),
            ("unit", "차", "포", "C1", "staff"),
        ]
        assert find("차", "C1", kind="unit", item="F1").own[0].ratio == 10
    assert (
        f"테넌트 {a.tenant.pk} 의 애매한 말 2개를 못 옮김: 「파란.*약」, 「그거」"
        in capsys.readouterr().out
    )
