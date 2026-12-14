"""단어지도: 적힌 말을 코드로 찾고(`find`), 확인한 건에서 배운다(`learn`). 모두 문맥 테넌트 것만.

두 층이다. 그 거래처가 쓰는 말(`Found.own`)이 전체가 쓰는 말(`Found.common`)보다 앞선다 — 층 사이에
기준 자료의 이름을 끼우는 것은 부르는 쪽이다. 적힌 말 전체가 같을 때만(띄어쓰기·대소문자 무시) 맞은
것이고, 들어 있기만 하면 `Found.inside` 로 후보에만 낸다. 지금 기준 자료에 없는 코드는 내지 않는다.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from decimal import Decimal

from django.db import models, transaction
from django.db.models.functions import StrIndex
from sandcorp_kit.core.scoped import scoped_bulk_create, scoped_update

from orders.draft import key_of
from orders.models import Customer, Product, Word

LEARN_LIMIT = 40  # 이보다 긴 말은 배우지 않는다


# ── 찾기 ─────────────────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Hit:
    id: str  # 단어지도의 줄 — 값의 근거
    code: str  # 품목·거래처 코드. 단위 줄이면 정한 단위
    source: str  # `Word.Source`
    ratio: float | None = None  # 단위 줄의 배수


@dataclass(frozen=True)
class Found:
    own: tuple[Hit, ...] = ()  # 그 거래처가 쓰는 말
    common: tuple[Hit, ...] = ()  # 전체가 쓰는 말 — 앞선 출처(직원 → 단가표 → AI)의 것만
    others: tuple[str, ...] = ()  # 다른 거래처가 쓰는 뜻: 값을 채우지 않고 물을 때 보기로만
    inside: tuple[str, ...] = ()  # 말이 글에 들어 있기만 한 코드(그 거래처·전체): 후보에만


def find(text: str, customer: str = "", *, kind: str = Word.Kind.ITEM, item: str = "") -> Found:
    """적힌 말 `text` 의 뜻. `customer` 는 거래처 코드(모르면 빈 글), 단위는 품목 `item` 과 함께.

    거래처를 부르는 말(`kind=CUSTOMER`)은 층이 없어 모두 `common` 이다 — 코드가 둘이면 묻는다.
    """
    key = key_of(text)
    if not key:
        return Found()
    if kind == Word.Kind.UNIT:
        live = models.Q(item__in=Product.objects.values("code"))
    else:
        master = Customer if kind == Word.Kind.CUSTOMER else Product
        live = models.Q(code__in=master.objects.values("code"))
    rows = (
        Word.objects.filter(live, kind=kind, item=item, deleted=False)
        .annotate(at=StrIndex(models.Value(key), models.F("key")))
        .filter(at__gt=0)
        .order_by("id")
    )
    own: list[Hit] = []
    common: list[Hit] = []
    others: dict[str, None] = {}
    inside: dict[str, None] = {}
    for row in rows:
        mine = bool(customer) and row.customer == customer
        if row.key != key:
            if kind != Word.Kind.UNIT and (mine or not row.customer):
                inside[row.code] = None
        elif mine:
            own.append(Hit(row.pk, row.code, row.source, row.ratio))
        elif row.customer:
            others[row.code] = None
        else:
            common.append(Hit(row.pk, row.code, row.source, row.ratio))
    if kind != Word.Kind.CUSTOMER and common:
        first = min((h.source for h in common), key=Word.Source.values.index)
        common = [h for h in common if h.source == first]
    return Found(tuple(own), tuple(common), tuple(others), tuple(inside))


def own_unit(customer: str, item: str, said: str) -> tuple[str, float] | None:
    """그 거래처가 정해 둔 환산 (단위, 배수). 다르게 정한 것이 둘이면 모른다."""
    hits = find(said, customer, kind=Word.Kind.UNIT, item=item).own
    found = {(h.code, h.ratio) for h in hits if h.ratio}
    return found.pop() if len(found) == 1 else None


# ── 배우기 ───────────────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Line:
    """확인한 품목 줄. 적힌 말(원문 인용)이 비면 근거 없는 줄이다."""

    said: str = ""
    code: str = ""
    fixed: bool = False  # 직원이 품목을 고쳤다
    past: bool = False  # 「지난 주문」으로 채운 값
    unit_said: str = ""  # 적힌 단위와 그 수
    qty_said: Decimal | float | None = None
    unit: str = ""  # 확인한 단위와 수량
    qty: Decimal | float | None = None


@dataclass(frozen=True)
class Checked:
    """확인한 건에서 배울 것. 거래처 코드가 없으면(새 거래처 대기) 배우지 않는다."""

    customer: str = ""
    customer_said: str = ""  # 거래처를 부른 말
    customer_fixed: bool = False  # 직원이 거래처를 고쳤다
    lines: tuple[Line, ...] = ()


def _short(word: str) -> str:
    """배울 수 있는 말이면 앞뒤를 다듬은 말, 아니면 빈 글."""
    said = word.strip()
    return said if len(said) <= LEARN_LIMIT and key_of(said) else ""


def _unit(line: Line, p: Product, customer: str) -> None:
    """말 단위가 품목의 단위(묶음 낱개)가 아니고 단위를 품목 것으로 정했으면 배수를 쌓는다."""
    said = _short(line.unit_said)
    known = {key_of(p.unit), key_of(p.pack_piece)}
    if not said or key_of(said) in known or key_of(line.unit) != key_of(p.unit):
        return
    if not line.qty_said or not line.qty or line.qty_said <= 0 or line.qty <= 0:
        return
    ratio = round(float(line.qty) / float(line.qty_said), 6)
    _remember(Word.Kind.UNIT, said, p.unit, customer, item=p.code, ratio=ratio)


def _remember(
    kind: str, said: str, code: str, customer: str, item: str = "", ratio: float | None = None
) -> Word:
    row, _ = Word.objects.update_or_create(
        kind=kind,
        key=key_of(said),
        code=code,
        customer=customer,
        item=item,
        ratio=ratio,
        source=Word.Source.STAFF,
        defaults={"word": said, "deleted": False},
    )
    return row


@transaction.atomic
def learn(checked: Checked) -> None:
    """확인한 말을 그 거래처 층에 쌓는다(거래처를 부르는 말은 층 없이). 다르게 확인한 것은 둘 다
    남아 다음에 묻는다. 전체 층에는 넣지 않는다.

    배우지 않는 것: 거래처 코드가 없는 건, 근거 없는 줄, 40자 넘는 말, 고치지 않은 「지난 주문」 값,
    고치지 않았는데 기준 이름과 같은 말.
    """
    customers = dict(Customer.objects.values_list("code", "name"))
    if checked.customer not in customers:
        return
    if (said := _short(checked.customer_said)) and (
        checked.customer_fixed or key_of(said) not in {key_of(n) for n in customers.values()}
    ):
        _remember(Word.Kind.CUSTOMER, said, checked.customer, "")
    products = {p.code: p for p in Product.objects.all()}
    names = {key_of(p.name) for p in products.values()}
    for line in checked.lines:
        p = products.get(line.code)
        if p is None or not line.said.strip():
            continue
        said = _short(line.said)
        if said and (line.fixed or not (line.past or key_of(said) in names)):
            _remember(Word.Kind.ITEM, said, p.code, checked.customer)
        _unit(line, p, checked.customer)


@transaction.atomic
def learn_units(units: Mapping[tuple[str, str, str], tuple[str, float]]) -> None:
    """사람이 정한 환산 (거래처, 품목, 말 단위) → (단위, 배수)만 그 거래처 층에 쌓는다."""
    customers = set(Customer.objects.values_list("code", flat=True))
    for (customer, item, unit_said), (unit, ratio) in units.items():
        if customer in customers and (said := _short(unit_said)):
            _remember(Word.Kind.UNIT, said, unit, customer, item=item, ratio=round(ratio, 6))


# ── 전체 층에 넣고 지우기 ─────────────────────────────────────────────────────────────────


def _common(kind: str, word: str, code: str, source: str) -> Word | None:
    said = word.strip()
    key = key_of(said)
    if not key or max(len(said), len(key)) > 200 or not 0 < len(code) <= 32:
        return None  # 칸에 담기지 않는 말은 넣지 않는다
    return Word(kind=kind, word=said, key=key, code=code, source=source)


def _add(kind: str, pairs: Iterable[tuple[str, str]], source: str) -> None:
    """(말, 코드)를 전체 층에 더한다. 이미 있는 말은 그대로 두고, 단가표·AI 에서 지운 말은 둘 중
    어느 쪽도 되살리지 않는다."""
    gone = set(
        Word.objects.filter(
            kind=kind,
            customer="",
            source__in=(Word.Source.SHEET, Word.Source.AI),
            deleted=True,
        ).values_list("key", "code")
    )
    rows = [
        w
        for word, code in pairs
        if (w := _common(kind, word, code, source)) and (w.key, w.code) not in gone
    ]
    scoped_bulk_create(Word, rows, ignore_conflicts=True)


@transaction.atomic
def set_sheet(pairs: Iterable[tuple[str, str]]) -> None:
    """전체 층의 단가표 품목 말을 지금 단가표의 (다른 이름, 코드)로 맞춘다."""
    pairs = list(pairs)
    wanted = {(key_of(word), code) for word, code in pairs}
    old = Word.objects.filter(
        kind=Word.Kind.ITEM, customer="", source=Word.Source.SHEET, deleted=False
    )
    stale = [pk for pk, k, c in old.values_list("pk", "key", "code") if (k, c) not in wanted]
    old.filter(pk__in=stale).delete()
    _add(Word.Kind.ITEM, pairs, Word.Source.SHEET)


def suggest(pairs: Iterable[tuple[str, str]], kind: str = Word.Kind.ITEM) -> None:
    """AI 가 제안한 부르는 말 (말, 코드)."""
    _add(kind, pairs, Word.Source.AI)


def remove(word_id: str) -> None:
    """말을 지운다. 줄은 남겨 단가표·AI 가 되살리지 않게 한다."""
    scoped_update(Word.objects.filter(pk=word_id), deleted=True)


class Invalid(ValueError):
    """고칠 수 없는 값. `field` 는 `word`·`code`·`ratio`."""

    def __init__(self, field: str, text: str) -> None:
        super().__init__(text)
        self.field = field


@transaction.atomic
def edit(row: Word, *, word: str, code: str, ratio: float | None = None) -> str:
    """직원이 말·코드(단위 줄은 배수)를 고친다. 옛 줄은 지우고 직원 말을 남겨, 단가표·AI 가 옛
    뜻을 되살리지 않는다. 남은 줄의 id — 바뀐 것이 없으면 그 줄 그대로다."""
    said, code = word.strip(), code.strip()
    if not key_of(said) or len(said) > LEARN_LIMIT:
        raise Invalid("word", f"말은 {LEARN_LIMIT}자까지 적습니다.")
    if row.kind == Word.Kind.UNIT:
        code = row.code  # 단위는 품목의 것이다
        if ratio is None or not 0 < ratio < float("inf"):
            raise Invalid("ratio", "배수는 0보다 큰 수입니다.")
        ratio = round(ratio, 6)
    else:
        master = Customer if row.kind == Word.Kind.CUSTOMER else Product
        if not master.objects.filter(code=code).exists():
            raise Invalid("code", "기준 자료에 없는 코드입니다.")
        ratio = None
    if (said, code, ratio) == (row.word, row.code, row.ratio):
        return row.pk
    remove(row.pk)
    return _remember(row.kind, said, code, row.customer, item=row.item, ratio=ratio).pk


def can_promote(row: Word) -> bool:
    """전체로 올릴 수 있는 것은 한 거래처의 품목·단위 말이다(거래처를 부르는 말은 층이 없다)."""
    return bool(row.customer) and row.kind != Word.Kind.CUSTOMER


@transaction.atomic
def promote(row: Word) -> None:
    """거래처의 말을 전체 층에 직원 말로 올린다. 그 거래처의 말은 그대로 둔다."""
    if can_promote(row):
        _remember(row.kind, row.word, row.code, "", item=row.item, ratio=row.ratio)
