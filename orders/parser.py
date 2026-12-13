"""카톡 주문 글 → 초안: 규칙 기반 해석기(AI 호출 없음, 결정적).

시제품(parser.js)을 그대로 옮겼다. 원칙: 하나로 안 정해지면 추측하지 않고 비운 뒤 까닭을 남긴다.
단가는 참고만 한다. 거래처·품목·별칭·환산·애매한 말은 코드가 아니라 테넌트 기준 자료
(`Reference`)로 받는다.
"""

from __future__ import annotations

import bisect
import itertools
import re
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, field, fields, replace
from datetime import date, timedelta
from functools import cached_property, lru_cache
from typing import Any, Literal, TypedDict

from connector.common_model import EXTRA_PREFIX, OLD_COLUMNS

Kind = Literal["order", "change", "cancel", "inquiry", "other"]
KIND_LABEL: dict[str, str] = {
    "order": "새 주문",
    "change": "기존 주문 변경",
    "cancel": "기존 주문 취소",
    "inquiry": "기존 주문 확인 요청",
    "other": "주문 아님",
}
SOURCES = ("카톡", "전화", "영업")
CANCELLED = "취소"

type Number = int | float


def _n(value: Number) -> Number:
    """정수로 떨어지는 값은 int 로(시제품의 JS 수와 같은 글자로 보이게)."""
    return int(value) if float(value).is_integer() else value


def number(value: object) -> Number:
    """Decimal·문자열 수 → 해석기 수(정수면 int)."""
    return _n(_num(value))


def _num(value: object) -> float:
    if isinstance(value, bool) or value is None or value == "":
        return 0.0
    try:
        return float(str(value))
    except ValueError:
        return float("nan")


# ── 기준 자료 ────────────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Customer:
    code: str
    name: str
    contact: str = ""
    phone: str = ""
    extra: tuple[tuple[str, str], ...] = ()  # 고객사가 정한 추가 칸 (이름, 값)
    address: str = ""

    def value(self, key: str) -> str:
        """추가 칸 값. 칸이 없으면 빈 글."""
        return next((value for name, value in self.extra if name == key), "")

    @property
    def base(self) -> str:
        return re.sub(r"\(.*?\)", "", self.name).strip()


@dataclass(frozen=True)
class Pack:
    per: int
    piece: str


@dataclass(frozen=True)
class Product:
    code: str
    name: str
    spec: str
    unit: str
    price: int | None = None
    aliases: tuple[str, ...] = ()
    pack: Pack | None = None


@dataclass(frozen=True)
class Vague:
    pattern: str
    candidates: tuple[str, ...]
    why: str

    @property
    def regex(self) -> re.Pattern[str]:
        return re.compile(self.pattern)


@dataclass(frozen=True)
class Alias:
    word: str
    code: str


@dataclass(frozen=True)
class Reference:
    """테넌트 하나의 기준 자료."""

    customers: tuple[Customer, ...] = ()
    products: tuple[Product, ...] = ()
    vague: tuple[Vague, ...] = ()
    twin_key: str = ""  # 동명 구분 역할의 추가 칸 이름. 지정이 없으면 빈 글
    owner_key: str = ""  # 넘길 담당자 역할의 추가 칸 이름

    @cached_property
    def shared_names(self) -> frozenset[str]:
        """거래처 둘 이상이 쓰는 이름."""
        counted = Counter(norm(c.name) for c in self.customers)
        return frozenset(name for name, count in counted.items() if count > 1)

    def shares_name(self, c: Customer) -> bool:
        return norm(c.name) in self.shared_names

    def twin(self, c: Customer | None) -> str:
        """그 거래처를 동명과 가르는 값 — 화면에 보이는 값의 규칙은 여기 하나다(#404).
        동명 구분 역할의 칸, 역할이 없으면 동명일 때만 주소."""
        if c is None:
            return ""
        if self.twin_key:
            return c.value(self.twin_key)
        return c.address if self.shares_name(c) else ""

    def owner(self, c: Customer | None) -> str:
        """그 거래처의 넘길 담당자."""
        return c.value(self.owner_key) if c and self.owner_key else ""

    def customer(self, code: str | None) -> Customer | None:
        return next((c for c in self.customers if c.code == code), None)

    def product(self, code: str | None) -> Product | None:
        return next((p for p in self.products if p.code == code), None)

    def pack(self, code: str | None) -> Pack | None:
        found = self.product(code)
        return found.pack if found else None

    @cached_property
    def aliases(self) -> list[Alias]:
        """품목을 찾는 말 — 다른 이름과 품목 이름(#285). 긴 말부터. 한 글자 이름은 다른 낱말 속에
        흔해 뺀다."""
        found = [
            Alias(word, p.code)
            for p in self.products
            for word in dict.fromkeys(
                [*map(norm, p.aliases), norm(p.name) if len(norm(p.name)) > 1 else ""]
            )
            if word
        ]
        return sorted(found, key=lambda a: -len(a.word))

    @cached_property
    def units(self) -> dict[str, str]:
        """단가표의 단위 이름(단위·묶음 낱개): 대소문자 접은 것 → 단가표 표기."""
        names = (u.strip() for p in self.products for u in (p.unit, p.pack.piece if p.pack else ""))
        return {u.casefold(): u for u in names if u and not u[0].isdigit()}


# ── 초안·장부 자료 ────────────────────────────────────────────────────────────────────────


@dataclass
class CustomerPick:
    code: str | None
    candidates: list[str] = field(default_factory=list)
    reason: str = ""
    warn: str = ""


@dataclass
class Line:
    raw: str = ""  # 이 품목을 읽은 글 조각(쉼표·점에서 끊긴다) — 화면의 원문·밑줄 근거
    line_text: str = ""  # 그 조각이 든 글 줄 전체 — 확인하면 「받은 품목 글」(#358)
    item: str = ""  # 원문 조각 가운데 품목 이름으로 읽은 낱말(거래처·시간 말은 뺀 것)
    code: str | None = None
    item_cands: list[str] = field(default_factory=list)
    item_reason: str = ""
    qty_raw: Number | None = None
    unit_raw: str | None = None
    qty: Number | None = None
    unit: str | None = None
    unit_flag: str = ""
    conversion: str = ""
    price: Number | None = None
    qty_reason: str = ""
    from_qty: str = ""
    dup_ok: list[str] = field(default_factory=list)
    places: int = 1  # 「곳마다」를 고르면 곱할 곳 수 — 이 줄 원문에 적힌 곳만. 손으로 더한 줄은 1


@dataclass
class Row:
    """장부(주문운영 쪽 엑셀 + 아직 안 쓰인 확인 주문) 한 줄."""

    id: str
    received_at: str
    by: str = ""
    source: str = ""
    customer_name: str = ""
    customer_code: str | None = None
    customer_cands: list[str] = field(default_factory=list)
    item_raw: str = ""
    code: str | None = None
    qty: Number = 0
    unit: str = ""
    price: Number | None = None
    delivery_date: str = ""
    shipped: bool = False
    status: str = "정상"
    check: str = ""
    note: str = ""
    original: str = ""
    driver: str = ""
    seq: str = ""
    at: str = ""
    printed: bool = False
    alert: str = ""
    mismatch: bool = False  # 엑셀 사본에 같은 id 두 줄 — 그 id 로 쓰지 않는다
    unsynced: bool = False  # 앱에서 고쳤는데 아직 엑셀 사본에 없는 값
    anon: bool = False  # 파일 사본의 id 없는 줄 — 중복·지난 주문 판정에만 쓴다(`id` 는 임시)


LINK_MANUAL = "장부에서 직접 고치세요"  # 이을 주문이 id 없는 줄일 때


@dataclass
class Link:
    id: str
    summary: str
    code: str | None
    by: str


@dataclass
class PastOrder:
    id: str
    code: str
    qty: Number
    unit: str
    date: str
    summary: str


@dataclass
class Handoff:
    to: str
    reason: str


@dataclass
class HandoffRecord:
    at: str
    to: str
    customer: str
    text: str
    reason: str


@dataclass(frozen=True)
class UnitMemo:
    unit: str
    ratio: Number


@dataclass
class Consult:
    needed: bool = False
    reason: str = ""


@dataclass
class Ask:
    """줄로 담을 수 없어 사람이 골라야 확인되는 것. 답 전까지 `validate` 가 막는다."""

    kind: str
    words: list[str]  # 글에 적힌 말 — 화면과 Slack 에 그대로
    options: list[str]
    answer: str = ""  # 배송일 물음은 `delivery_date` 가 답이다

    @property
    def choices(self) -> list[tuple[str, str]]:
        """(고를 값, 그 값을 말한 말)."""
        return list(zip(self.options, self.words, strict=False))

    @property
    def unread(self) -> list[str]:
        """고를 값으로 못 읽은 말."""
        return self.words[len(self.options) :]


@dataclass
class Draft:
    original: str
    text: str
    sender: str
    at: str
    date: str
    kind: Kind
    kind_reason: str
    customer: CustomerPick
    lines: list[Line] = field(default_factory=list)
    delivery_date: str = ""
    date_flag: str = ""
    note: str = ""
    ref_past: bool = False
    past_orders: list[PastOrder] = field(default_factory=list)
    mentioned_codes: list[str] = field(default_factory=list)
    mentioned_qtys: list[str] = field(default_factory=list)
    links: list[Link] = field(default_factory=list)
    selected_links: list[str] = field(default_factory=list)
    link_note: str = ""
    dup_warn: list[str] = field(default_factory=list)
    consult: Consult = field(default_factory=Consult)
    photo: bool = False
    handoffs: list[Handoff] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    source: str = "카톡"
    more: bool = False
    unit_memory: dict[str, UnitMemo] = field(default_factory=dict)
    asks: list[Ask] | None = None  # None = 물음을 셈하기 전의 초안

    @property
    def date_ask(self) -> Ask | None:
        return next((a for a in self.asks or () if a.kind == "date"), None)

    @property
    def split_ask(self) -> Ask | None:
        return next((a for a in self.asks or () if a.kind == "split"), None)

    @property
    def places_ask(self) -> Ask | None:
        return next((a for a in self.asks or () if a.kind == "places"), None)

    def times(self, line: Line) -> int:
        """칸의 수량이 곱해지는 곳 수 — 「곳마다」를 고른 건의 그 줄만 1 보다 크다."""
        ask = self.places_ask
        return line.places if ask and ask.answer == "each" else 1

    @property
    def each_results(self) -> list[tuple[Line, Number]]:
        """「곳마다」를 고를 때 줄마다 나갈 수량."""
        if not (ask := self.places_ask):
            return []
        picked = replace(self, asks=[replace(ask, answer="each")])
        return [(x, ordered_qty(picked, x)) for x in self.lines if x.qty is not None]

    @property
    def date_guessed(self) -> bool:
        """글에 날짜 말이 없어 저절로 채운 배송일. 새 주문에만 쓴다(#372)."""
        return self.date_flag == DATE_GUESSED


@dataclass
class State:
    ledger: list[Row] = field(default_factory=list)
    handoffs: list[HandoffRecord] = field(default_factory=list)
    seq: int = 0
    unit_memory: dict[str, UnitMemo] = field(default_factory=dict)


class Missing(TypedDict):
    field: str
    msg: str


class MissingFields(ValueError):
    def __init__(self, missing: Sequence[Missing]) -> None:
        self.missing = list(missing)
        blank = [m["msg"] for m in missing if not m["field"].endswith(".dup")]
        dups = [m["msg"] for m in missing if m["field"].endswith(".dup")]
        parts = ([f"빈 칸: {', '.join(blank)}"] if blank else []) + (
            [f"장부에 같은 주문: {', '.join(dups)}"] if dups else []
        )
        super().__init__(" · ".join(parts))


# ── 도움 함수 ────────────────────────────────────────────────────────────────────────────


def norm(value: str | None) -> str:
    return re.sub(r"\s+", "", value or "").lower()


def customer_label(ref: Reference, c: Customer | None) -> str:
    """거래처 표시 줄 「이름 · 동명 구분 값 · 전화」. 빈 것은 뺀다."""
    return " · ".join(filter(None, (c.name, ref.twin(c), c.phone))) if c else ""


def short_customer_label(ref: Reference, c: Customer) -> str:
    """이름만으로 가려지면 이름, 동명이면 `customer_label`."""
    return customer_label(ref, c) if ref.shares_name(c) else c.name


def _apart(ref: Reference, c: Customer | None) -> str:
    """배차표에서 이름 뒤에 붙이는 동명 구분 — 확인 화면의 `short_customer_label` 그대로,
    그 표시까지 같은 거래처가 있으면 코드를 더한다. 이름이 하나뿐이면 빈 글."""
    if c is None or not ref.shares_name(c):
        return ""
    label = short_customer_label(ref, c)
    if any(o.code != c.code and customer_label(ref, o) == label for o in ref.customers):
        label = f"{label} · {c.code}"
    return label.removeprefix(c.name)


def product_label(p: Product | None) -> str:
    return f"{p.code} {p.name} {p.spec}/{p.unit}" if p else ""


def add_days(ymd: str, n: int) -> str:
    return (date.fromisoformat(ymd) + timedelta(days=n)).isoformat()


def _weekday(ymd: str) -> int:
    """일요일 0 … 토요일 6(JS getUTCDay)."""
    return (date.fromisoformat(ymd).weekday() + 1) % 7


def md(ymd: str) -> str:
    """ISO 날짜(때가 붙어도)는 「4/15」, 손으로 쓴 글(장부 배송일)은 그대로(#376)."""
    try:
        day = date.fromisoformat(ymd[:10])
    except ValueError:
        return ymd
    return f"{day.month}/{day.day}"


def match_customers(ref: Reference, name: str) -> list[Customer]:
    n = re.sub(r"(씨|님|사장님|사장)$", "", norm(name))
    if not n:
        return []
    hits = [c for c in ref.customers if n in (norm(c.name), norm(c.base), norm(c.contact))]
    if not hits:
        hits = [c for c in ref.customers if norm(c.name).startswith(n) and len(n) >= 2]
    return hits


def names_in(ref: Reference, text: str) -> list[Customer]:
    """글 안에 목록 이름 그대로 있는 거래처(AI·짐작 없이). 더 긴 이름 안의 이름은 뺀다."""
    hits = [c for c in ref.customers if c.name and c.name in text]
    return [h for h in hits if not any(h.name in o.name and h.name != o.name for o in hits)]


def customer_in_text(ref: Reference, text: str) -> CustomerPick | None:
    hits = names_in(ref, text)
    if not hits:
        return None
    if len(hits) == 1:
        return CustomerPick(hits[0].code, [], f"글 안의 거래처 이름 「{hits[0].name}」")
    names = "·".join(dict.fromkeys(h.name for h in hits))
    return CustomerPick(None, [h.code for h in hits], f"글 안의 거래처 이름 「{names}」 — 고르세요")


def eun(word: str) -> str:
    """받침에 맞는 은/는. 한글로 끝나지 않으면 `은(는)`."""
    last = word[-1:]
    if not "가" <= last <= "힣":
        return "은(는)"
    return "은" if (ord(last) - 0xAC00) % 28 else "는"


def resolve_customer(ref: Reference, name: str) -> CustomerPick:
    hits = match_customers(ref, name)
    if len(hits) == 1:
        return CustomerPick(hits[0].code)
    if not hits:
        reason = f"「{name}」{eun(name)} 거래처 목록에 없음" if name else "보낸 사람이 없음"
        return CustomerPick(None, [], reason)
    warn = ""
    twins = [value for h in hits if (value := ref.twin(h))]  # 빈 값은 같음으로 세지 않는다
    if len({h.phone for h in hits}) < len(hits):
        warn = "후보끼리 전화번호가 같음 — 거래처 중복 등록 의심"
    elif len(set(twins)) < len(twins):
        same = f"{ref.twin_key}이" if ref.twin_key else "주소가"
        warn = f"후보끼리 {same} 같음 — 전화번호로 구분"
    key = ref.twin_key or ("주소" if twins else "")
    how = f"{key}·전화" if key else "전화"
    return CustomerPick(
        None, [h.code for h in hits], f"「{name}」 동명 {len(hits)}곳 — {how}로 고르세요", warn
    )


# ── 수량 ─────────────────────────────────────────────────────────────────────────────────

_NATIVE_TENS = {
    "열": 10, "스물": 20, "스무": 20, "서른": 30, "마흔": 40,
    "쉰": 50, "예순": 60, "일흔": 70, "여든": 80, "아흔": 90,
}  # fmt: skip
_NATIVE_ONES = {
    "한": 1, "하나": 1, "두": 2, "둘": 2, "세": 3, "셋": 3, "석": 3, "네": 4, "넷": 4, "넉": 4,
    "다섯": 5, "여섯": 6, "일곱": 7, "여덟": 8, "아홉": 9,
}  # fmt: skip
_SINO = {"일": 1, "이": 2, "삼": 3, "사": 4, "오": 5, "육": 6, "칠": 7, "팔": 8, "구": 9}
_SINO_UNIT = {"십": 10, "백": 100, "천": 1000}
UNIT_ALIAS = {
    "포": "포", "포대": "포", "개": "개", "묶음": "묶음", "단": "묶음", "롤": "롤", "병": "병",
    "봉": "봉", "봉지": "봉", "박스": "박스", "상자": "박스", "통": "통",
}  # fmt: skip
_TENS = "열|스물|스무|서른|마흔|쉰|예순|일흔|여든|아흔"
_ONES = "다섯|여섯|일곱|여덟|아홉|하나|한|두|둘|세|셋|석|네|넷|넉"
_UNITS = "포대|포|묶음|개|단|롤|병|봉지|봉|박스|상자|통"
# 숫자 하나(자릿수 쉼표·소수 포함). 수량 찾기와 줄 나누기가 같은 것을 한 수로 본다(#293·#313).
_NUMBER = r"\d+(?:,\d{3}(?!\d))*(?:\.\d+)?"
# 숫자 뒤 말은 아는 것만 지나간다 — 모르는 말은 적힌 그대로 단위로 남겨 확인을 막는다(#307·#322).
# 아는 단위
_WRITTEN = frozenset(
    """가마 가마니 갑 개 개입 곽 관 권 그램 그루 근 꾸러미 다발 다스 단 대 돈 되 드럼 롤
    리터 마리 말 매 모 묶음 뭉치 미터 밀리 바구니 박스 벌 병 봉 봉지 부 상자 세트 셋트 속
    손 송이 쌍 알 자루 장 접 쪽 짝 채 척 축 카톤 캔 컨테이너 케이스 켤레 코 키로 킬로
    킬로그램 타 타래 통 톤 파레트 파렛트 판 팔레트 팩 평 포 포기 포대 포트 홉""".split()  # noqa: SIM905 — 낱말 목록
)
# 한 칸 띄어 써도 단위로 읽는 영문
_LATIN = frozenset("bag box cc ea g kg km l m mg ml pack pc pcs roll set t ton".split())  # noqa: SIM905
_DIMENSION = ("mm", "cm", "um")  # 길이 치수 — 단가표가 그 단위로 팔지 않으면 규격이다
# 이 말이 붙은 숫자는 수량이 아니다(때·기간·횟수·돈·곳)
_NOT_COUNT = tuple("개월 만원 천원 억원 원 시 번 호 층 월분 월 일 분 년".split())  # noqa: SIM905
# 나눠 보내거나 층·곳별로 되풀이한다는 말과, 그 횟수·기간·곳 — 둘 다 있으면 적힌 수가 전부가 아니다
_EVERY = re.compile(r"씩|마다|매주|매일|매월|매달|일주일에|한\s?달에")
_COUNTED = re.compile(
    rf"{_NUMBER}\s?(?:번(?!지|길)|일|개월|달|월|층|호)"
    r"|(?<![가-힣])(?:두|세|네|다섯|여섯|일곱|여덟|아홉|열)\s?(?:번|달|층)"
)
# 단위나 숫자 뒤에 덧붙는 조사·말끝
_TAIL = re.compile(
    r"(?:씩|만|요|이요|이랑|랑|이나|으로|로|까지|부터|정도|쯤|더|도|은|는|이|가|을|를|과|와|에|의|좀|꼭|"
    r"밖에|이면|면|마다|짜리|입니다|이에요|예요|이고|인데|하고|이상|이하|추가|및|또)*"
)
# 여기부터는 부탁·인사·때 말이라 뒤를 보지 않는다
_SPEECH = re.compile(
    r"부탁|보내|주세|주셔|주문|주라|줄래|줘|필요|갖다|가져|해|드려|드림|드립|요청|감사|고맙|"
    r"배송|배달|택배|바라|바랍|됨|됩|돼|주말|담주|새벽|오늘|내일|모레|글피|이번|다음|오전|오후|아침|저녁|점심|먼저|빨리|급|[월화수목금토일]요일"
)
_LONGER = re.compile("|".join(sorted(_WRITTEN, key=lambda u: (-len(u), u))))
_HALF = re.compile(r"\s?반(?![가-힣])")  # 「두 포 반」 — 반을 버리지 않는다
# 곱하기·치수 꼴(「2x15」「0.02 x 90」). 곱하지 않는다(#321).
_TIMES = re.compile(rf"{_NUMBER}\s?[xX×*]\s?{_NUMBER}(?!\d|\.\d)")


# 목록 번호 「1)」「2.」「①」「⑴」「1️⃣」 — 수량도 품목 이름도 아니다(#346). 「12. 20.」은 날짜다
_MARK = re.compile(
    r"[①-⒛❶-➓]|\d️?⃣"
    r"|(?<![^\s,;/·])(\()?(\d{1,2})([.)\]])(?!\d)"
    r"(?![^\S\n]*\d{1,2}[^\S\n]*(?:\.|일|$))(?=[^\S\n]*\S)"
    r"(?!(?<=\.)[^\S\n]*(?:지하|[A-Za-z]{1,2}-?)?\d+[층호])",  # 「1. 2층」은 곳 둘일 수 있다
    re.MULTILINE,
)
_BULLET = re.compile(r"[^\S\n]*(?:[-*•·][^\S\n]*)?")


def _unmark(text: str) -> str:
    """목록 번호를 같은 길이의 나눔표로 바꾼다. 줄 가운데 번호는 앞 번호에 이어지거나,
    여는 괄호 없는 「)」일 때만 번호다(「상토 10. 고토」의 10 은 수량)."""
    last = 0

    def separator(m: re.Match[str]) -> str:
        nonlocal last
        if m[2] is not None:
            start = text.rfind("\n", 0, m.start()) + 1
            before = text[start : m.start()]
            lone = not m[1] and m[3] == ")" and before.count("(") <= before.count(")")
            n = int(m[2])
            if not (lone or _BULLET.fullmatch(before) or (last and n == last + 1)):
                return m[0]
            last = n
        return ";" * len(m[0])

    return _MARK.sub(separator, text)


@lru_cache(maxsize=64)
def _qty_pattern(tenant_units: frozenset[str]) -> re.Pattern[str]:
    """수량 정규식. 단가표 단위는 대소문자 없이, 영문으로 끝나면 뒤에 영문이 없어야 한다
    (「m」은 「10mm」의 단위가 아니다). 한자어 수(「사장」)에는 고정 목록만 붙인다."""
    words = sorted({*_UNITS.split("|"), *tenant_units}, key=lambda u: (-len(u), u))
    units = "|".join(
        f"(?i:{re.escape(u)})" + ("(?![A-Za-z])" if u[-1].isascii() and u[-1].isalpha() else "")
        for u in words
    )
    others = "|".join(sorted(_WRITTEN - set(words), key=lambda u: (-len(u), u)))
    # 「열 다섯」「이십 오」는 띄어 써도 한 수다
    native = rf"(?<![가-힣])((?:{_TENS})(?:\s?(?:{_ONES}))?|(?:{_ONES}))\s?"
    sino = r"(?<![가-힣])((?:[일이삼사오육칠팔구십백천]*[십백천]\s)*[일이삼사오육칠팔구십백천]+)"
    return re.compile(
        rf"({_NUMBER})(?!\d|\.\d)(?!\s?(?:번지|번길))"  # 「1번지」는 주소
        rf"|{native}({units})"
        rf"|{sino}\s?({_UNITS})"
        rf"|{native}({others})"
    )


@dataclass(frozen=True)
class Qty:
    value: Number
    unit: str | None
    raw: str
    index: int
    end: int
    listed: bool = True  # 거짓이면 목록에 없어 적힌 그대로 남긴 단위


def _sino(s: str) -> int:
    total = cur = 0
    for ch in s:
        if ch in _SINO:
            cur = _SINO[ch]
        elif ch in _SINO_UNIT:
            total += (cur or 1) * _SINO_UNIT[ch]
            cur = 0
    return total + cur


def _native(s: str) -> int:
    value = 0
    for tens, n in _NATIVE_TENS.items():
        if s.startswith(tens):
            value = n
            s = s[len(tens) :].lstrip()
            break
    if s:
        value += _NATIVE_ONES.get(s, 0)
    return value


def _estimate(text: str, start: int, value: int, digits: dict[str, int]) -> bool:
    """바로 앞이 하나 작은 수인가 — 「두 세 포」「이 삼 포」는 어림이다."""
    before = re.search(r"(?<![가-힣])([가-힣])\s\Z", text[:start])
    return before is not None and digits.get(before[1]) == value - 1


def _names_item(ref: Reference | None, text: str) -> bool:
    """`text` 가 품목 이름(다른 이름·흐린 말)으로 시작하는가."""
    if ref is None:
        return False
    rest = norm(text)
    return any(rest.startswith(a.word) for a in ref.aliases) or any(
        v.regex.match(text) for v in ref.vague
    )


def _follows(ref: Reference | None, text: str) -> bool:
    """단위(또는 숫자) 바로 뒤에 와도 되는 글인가 — 조사·부탁·때 말이거나 품목 이름."""
    m = re.match(r"[가-힣]*", text)
    run = m[0] if m else ""
    if not run or _names_item(ref, text):
        return True
    cut = _SPEECH.search(run)
    return bool(_TAIL.fullmatch(run[: cut.start()] if cut else run))


@dataclass(frozen=True)
class _Unit:
    name: str | None = None  # None 이면 안 적었다
    size: int = 0  # 숫자 뒤에서 단위가 차지한 글자 수
    listed: bool = True  # 거짓이면 목록에 없어 적힌 그대로


def _after_number(ref: Reference | None, after: str) -> _Unit | None:
    """숫자 뒤 글의 단위. 수량이 아닌 숫자(때·돈·치수)면 None. 한 칸 띄어 써도 똑같이 가른다:
    아는 단위 / 조사·부탁·때 말·품목 이름(안 적음) / 그 밖은 적힌 그대로(막힘)."""
    units = ref.units if ref else {}
    spaced = after.startswith(" ")
    text = after[spaced:]
    if text.startswith("만"):  # 「1만 포」의 만은 조사가 아니다 — 「2만 더」와 뒤의 단위로 가른다
        rest = _after_number(ref, text[1:])
        if rest is None:  # 「5만 원」
            return None
        if rest.name:
            return _Unit(text[: 1 + rest.size], spaced + 1 + rest.size, False)
    m = re.match(r"[A-Za-z]+|[가-힣]+", text)
    if not m:
        return _Unit()
    run = m[0]
    if run.isascii():
        low = run.casefold()
        if low in units:
            return _Unit(units[low], spaced + len(run))
        if low in _DIMENSION:
            return None
        # 「3 A4」는 규격, 「10 USB」가 품목 이름이면 단위가 아니다
        spec = text[len(run) :][:1].isdigit() or _names_item(ref, text)
        if spaced and low not in _LATIN and spec:
            return _Unit()
        return _Unit(run, spaced + len(run), False)
    for word in sorted({*_WRITTEN, *_UNITS.split("|"), *units}, key=len, reverse=True):
        if run.startswith(word) and _follows(ref, text[len(word) :]):
            name = units.get(word) or UNIT_ALIAS.get(word)
            return _Unit(name or word, spaced + len(word), name is not None)
    if any(run.startswith(w) and _follows(ref, text[len(w) :]) for w in _NOT_COUNT):
        return None
    if _follows(ref, text):
        return _Unit()
    cut = _SPEECH.search(run)
    word = run[: cut.start()] if cut else run
    return _Unit(word, spaced + len(word), False)


def _part_of_word(before: str) -> bool:
    """영문자에 붙은 숫자(A4·M10)인가(#315). 홀로 선 x 는 곱하기(「볼펜x3」)."""
    return bool(re.search(r"[A-Za-z]$", before)) and not re.search(r"(?<![\dA-Za-z])[xX]$", before)


def _mask_item_numbers(ref: Reference | None, text: str) -> str:
    """품목 이름·규격 속 숫자를 가린다 — 「복합비료 21-17-17」의 21, 「생수 500ml」의 500 은 수량이
    아니다. 이름은 목록 그대로(#71)뿐 아니라 별칭 바로 뒤에 이름의 숫자 꼬리가 붙은 꼴(#160)도,
    규격은 글에서 잡힌 품목의 것만(#294). 길이는 그대로라 찾은 자리로 원문을 자를 수 있다."""
    if ref is None:
        return text
    found = set(find_aliases(ref, text))
    for p in sorted(ref.products, key=lambda x: len(x.name), reverse=True):
        if any(ch.isdigit() for ch in p.name):
            # 이름으로 찾을 때처럼(#285) 띄어쓰기·대소문자는 가리지 않는다.
            name = r"\s*".join(map(re.escape, "".join(p.name.split())))
            text = re.sub(f"(?i){name}", lambda m: re.sub(r"\d", "#", m[0]), text)
    for p in ref.products:
        tail = _digit_tail(p.name)
        if not tail or not p.aliases:
            continue
        leads = "|".join(
            r"\s*".join(map(re.escape, w)) for w in sorted(p.aliases, key=len, reverse=True)
        )
        # 꼬리 뒤의 「일」은 날짜다(「상토 20일 배송」)
        pattern = rf"(?i)(?:{leads})\s*({r'\s*'.join(map(re.escape, tail))})(?!\s?일(?!요))"
        text = re.sub(
            pattern,
            lambda m: m[0][: m.start(1) - m.start()] + re.sub(r"\d", "#", m[1]),
            text,
        )
    for spec in [p.spec for p in ref.products if p.code in found]:
        # 붙여 쓴 규격 전체, 그다음 그 낱말들. 띄어쓰기·대소문자는 가리지 않는다.
        for word in dict.fromkeys(["".join(spec.split()), *spec.split()]):
            if any(ch.isdigit() for ch in word):
                text = re.sub(_spec_pattern(ref, word), lambda m: re.sub(r"\d", "#", m[0]), text)
    return text


def _spec_pattern(ref: Reference, word: str) -> str:
    """규격 낱말 하나를 찾는 정규식. 다른 수의 일부(「0.5」 속 5)는 아니다. 맨 숫자나 숫자+수량
    단위(「100」「1000개」)는 그대로 수량일 수 있어, 그 줄 뒤에 수가 또 있을 때만 규격이다."""
    pattern = r"\s*".join(map(re.escape, word))
    if word[0].isdigit():
        pattern = r"(?<!\d)(?<!\d[.,])" + pattern
    if word[-1].isdigit():
        pattern += r"(?!\d|[.,]\d)"
    units = {*_UNITS.split("|"), *ref.units}
    if (m := re.fullmatch(r"\d[\d,]*(\D*)", word)) and (not m[1] or m[1].casefold() in units):
        pattern += r"(?=[^\d\n]*\d)"
    return f"(?i){pattern}"


def _digit_tail(name: str) -> str:
    """이름에서 숫자 든 첫 낱말부터 끝까지 — 「들찬 복합비료 21-17-17」→「21-17-17」."""
    words = name.split()
    for i, w in enumerate(words):
        if any(ch.isdigit() for ch in w):
            return " ".join(words[i:])
    return ""


PHONE = re.compile(r"(?<![\d-])0\d{1,2}[- .]?\d{3,4}[- .]?\d{4}(?![\d-])")


# ── 날짜 말 ──────────────────────────────────────────────────────────────────────────────
# 날짜 말은 여기 한 곳에서 찾는다. 배송일·비고의 날짜 붙임·수량에서 가리기가 같이 쓴다.
_WD = "[월화수목금토일]"
_MONTH = r"(?:1[0-2]|0?[1-9])"
# 날짜 뒤에 붙인 요일 — 「18일(금)」「18일 금요일」
_DAY_OF_WEEK = rf"(?:\s?\(\s?(?P<pw>{_WD})(?:요일|욜)?\s?\)|\s?(?P<pw2>{_WD})(?:요일|욜))?"
# 「N일」 뒤에 오면 날짜가 아니라 기간·횟수다
_NOT_A_DAY = r"(?!\s?(?:간|동안|치|분|마다|째|차|장|씩|당|권|용|걸|뒤|후|에\s?한\s?번)|\s?\d+\s?회)"
# 때 말 뒤에 다른 낱말이 이어지면 이름이다(「월말상사」)
_ENDS = r"(?=$|[^가-힣]|까지|에|쯤|경|중|안|전|부터|마다|이|은|는|도|요|만)"
_SPANS = {
    **{"하루": 1, "이틀": 2, "사흘": 3, "나흘": 4, "닷새": 5, "엿새": 6, "이레": 7},
    **{"여드레": 8, "아흐레": 9, "열흘": 10, "보름": 15},
}
_SPAN_WORD = rf"(?:{'|'.join(_SPANS)}|(?:일|한)\s?주일?|두\s?주일?)"
_DOTTED = (
    rf"(?<![\d/.\-])(?P<pm>{_MONTH})\.\s?(?P<pd>3[01]|[12]\d|0?[1-9])"
    rf"(?=\.(?!\d)|\s?\(\s?{_WD}|\s?(?:까지|배송|도착|출고|납품))\.?"
)
_DATE_SAID = re.compile(
    "|".join(
        (
            r"(?P<span>(?<![\d.])\d{1,2}\s?일?\s?[~∼]\s?\d{1,2}\s?일)",
            rf"(?P<within>(?:(?<![\d.])\d{{1,3}}\s?(?:일|주일?)|{_SPAN_WORD})\s?"
            r"(?:안에|안으로|이내|내로|내에))",
            r"(?P<recur>(?:매주|매달|매월|격주)(?:\s?(?:[월화수목금토일](?:요일|욜)|\d{1,2}\s?일))?"
            + _ENDS
            + ")",
            r"(?P<part>(?:(?<!\d)\d{1,2}\s?월|이번\s?달|이달|다음\s?달|담\s?달|내달|올해|내년)\s?"
            r"(?:초순|중순|하순|초|중(?!순)|말(?!고|씀)|(?:\d|첫|둘|셋|넷|다섯)(?:째)?\s?주))",
            rf"(?:(?P<yr>내년|올해|(?<!\d)(?:20)?\d\d\s?년)\s?)?(?:(?<![\d/.])(?P<mo>\d{{1,2}})\s?월"
            rf"|(?P<mrel>이번\s?달|다음\s?달|담\s?달|내달))\s?(?P<d>\d{{1,2}})"
            rf"(?:\s?일{_NOT_A_DAY}|(?=\s?(?:까지|배송|도착|출고|납품)))",
            rf"(?<![\d/.\-])(?P<sm>{_MONTH})/"
            r"(?P<sd>3[01]|[12]\d|0?[1-9])(?![\d/.\-])"
            r"(?!\s?(?:포|박스|봉|개|롤|말(?!까)|통|상자|병|자루|권|대|장|묶음|층|호|인치|[kKgGlLeE]))",
            _DOTTED,
            rf"(?P<off>(?<![\d.])\d{{1,3}}\s?(?:일|주일?)|{_SPAN_WORD})\s?(?:뒤|후)"
            r"(?!\s?(?:에\s?)?입금)",
            r"(?P<few>(?:며칠|(?:한|두|세|\d)\s?달)\s?(?:뒤|후|내|안))",
            rf"(?:(?P<wk>다다음|이번|다음|지난|저번|담|차(?=\s?주)|금(?=\s?주)|매|오는)\s?(?:주\s?)?)?"
            rf"(?P<wd>{_WD})(?:요일|욜)",
            rf"(?<![\d/.\-])(?<!\d)(?:(?P<drel>이번\s?달|다음\s?달|담\s?달|내달)\s?)?"
            rf"(?P<dd>3[01]|[12]\d|0?[1-9])\s?일{_NOT_A_DAY}",
            r"(?P<rel>(?<![실국안시])(?:내일모레|내일모래|내일)|오늘|금일|낼모레|낼모래|모레|글피"
            r"|낼(?=\s?(?:까지|배송|도착|오전|오후|아침|중|에|$))|당일(?=\s?(?:배송|도착|출고|납품)))",
            r"(?P<vague>(?:(?:이번|다음|담|다다음)\s?주(?:\s?(?:초|중반|중|말|후반|초반))?"
            r"|(?:(?:이번|다음|담)\s?)?주말|주중|월초|월말|연말|연초|다음\s?달|담\s?달|내달|내년"
            r"|(?<![가-힣])(?:설날?|추석|명절|연휴|크리스마스|성탄절|김장|파종|정식|수확|모내기|장마)\s?(?:연휴\s?)?"
            r"(?:전|후|(?:지나|끝나|쇠)(?:고|서|면)?)"
            r"|(?<![가-힣])(?:차주|금주)(?=\s?(?:에|까지|중|초|말|쯤|배송|도착|안|$))|(?:이번\s?달|이달|올해)(?=\s?(?:안|중|내|까지))"
            r"|(?:첫|둘|셋|넷|다섯)째\s?주|장날"
            r"|(?<!\d)\d{1,2}\s?월(?=\s?(?:에|까지|쯤|경|안|중으로|전에)))" + _ENDS + ")",
        )
    )
)
_WEEKDAY_AFTER = re.compile(_DAY_OF_WEEK)
# 상대 날 말에 붙여 쓸 수 있는 것 — 조사·말끝, 때 말, 보내 달라는 말. 다른 글자가 붙으면
# 어느 날인지 모른다(#428)
_AFTER_DAY = re.compile(
    r"(?![가-힣])|까지|까진|부터|쯤|경|중|안|전|에|은|는|도|요|이|인|임|입|날|자|로|만|의|랑|하고|나|엔"
    r"|상차|하차|수령|인수|픽업|내|분|치|건|꺼|거|껀|야|면|였|오전|오후|아침|점심|저녁|새벽|낮|밤|일찍|첫"
    r"|배송|배달|도착|출고|납품|보내|갖|가져|갔|받|필요|부탁|꼭|좀|쓸|쓰|사용|주|넣|실|올|해|할|될|되|못|갈|가|들"
)
# 인사말의 때 말(「즐거운 주말」「다음 주에 봬요」)은 날짜가 아니다
_GREET_BEFORE = re.compile(r"(?:즐거운|좋은|행복한|편안한|따뜻한|멋진|남은)\s?\Z")
_GREET_AFTER = re.compile(
    r"(?:도|은|에)?\s?(?:하루도?\s?)?(?:잘\s?(?:보내|쉬)|되세요|되십시오|되시|보내세요|수고|고생|"
    r"좋은|즐거운|행복|봐요|뵐|뵙|봬|만나)"
)
# 지난 일의 날(「어제 받은」「10일에 주문한」)은 배송일이 아니다
_PAST_BEFORE = re.compile(r"(?:지난|저번|작년|어제|그제)\s?\Z")
_PAST_AFTER = re.compile(
    r"\s?(?:에|에는|자로|날|꺼|거)?\s?(?:주문한|주문했|주문드린|받은|받았|보낸|보냈|보내신|보내주신|"
    r"주신|하신|말한|말씀드린|통화한|시킨|들어온|산\s|가져간)"
)
# 돈 말과 한 마디에 있는 날은, 그 뒤에 배송 말이 없으면 배송일이 아니다(「입금은 20일에 할게요」)
_PAY_WORD = r"(?:입금|결제|송금|계산서|명세서|영수증|수금|정산|잔금|대금|외상|청구|납부)"
_PAID_AFTER = re.compile(rf"\s?(?:까지|에|에는|자로|날)?\s?(?:{_PAY_WORD})")
_DELIVER = re.compile(r"배송|배달|보내|도착|납품|갖다|가져|받|출고|실어|내려|필요|부탁")
_CLAUSE_END = re.compile(r"[,.!?\n;·]")
_ITEM_HEAD = "품명|품목|상품명?"  # 품목을 통틀어 이르는 말
_DELIVER_WORDS = "배송|배달|도착|납품|출고|납기"
_ORDER_WORDS = "주문|발주"
# 돈·배송이라고 이름 붙여 적은 날(「입금은 오늘 배송은 20일」)
_PAY_LABEL = re.compile(rf"{_PAY_WORD}(?:일)?(?:은|는)\s?\Z")
_DELIVER_LABEL = re.compile(rf"(?:{_DELIVER_WORDS})(?:일)?(?:은|는)?\s?\Z")
# 주문·전화·날씨를 말한 날(「오늘 주문합니다」「내일 전화 주세요」)은 배송일이 아니다
_OTHER_DAY = re.compile(
    r"\s?(?:(?:은|는|에|도)?\s?(?:(?:오전|오후|아침|저녁)\s?(?:에\s?)?)?(?:전화|연락|통화)"
    r"|전\s?(?:에\s?)?(?:시킨|시켰|주문\s?(?:한|했|드린|드렸))"
    r"|주문\s?(?:합니다|해요|하면|드립|드려|이요|이에요|넣|할게)"
    r"|(?:은|는|도)?\s?(?:날씨|[비눈](?:가|이|도)?\s?(?:오|온|와|옵|내)(?!면)))"
)

# ── 배송일이 아닌 날(#338) ────────────────────────────────────────────────────────────────
# 적혀 있어도 그날 보내라는 말이 아니면 못 정한 날로 보고 날짜 물음으로 보낸다.
# 날 바로 뒤: 그 앞뒤의 날을 말하거나, 그날을 빼라거나, 그날 전화하라는 말
_OFF_NEXT = re.compile(
    r"\s?(?:(?:이)?전(?:에는|에|까지|으로|엔)?(?![가-힣])|이후|지나|넘어|다음(?!\s?[주달])"
    r"|(?:은|는|에는|엔)?\s?(?:빼고|빼|제외|말고))"
)
# 같은 마디에서 보내 달라는 말보다 앞: 못 받는 날이거나 다른 일의 날
_ASKS_DELIVERY = re.compile(r"(?:보내|갖다|가져다|놔|넣어)\s?(?:주|줘)(?!지)|부탁|주세요|주셔요")
_OFF_CLAUSE = re.compile(
    r"안\s?(?:돼(?!면)|되(?!면)|됩|됨|된)|[못안]\s?받|불가|휴무|휴일|휴가|휴업|쉬어|쉽니|쉬는|쉬니|쉬고|쉼"
    r"|쉴\s?(?:거|예정)|비워|비웁|비울|부재(?!\s?(?:시|중이면))"
    r"|(?<!상관)(?<!상관 )(?<!문제)(?<!문제 )"
    r"없(?:어|으니|으므로|고|습|을(?!\s?(?:때|시|경우))|는(?!\s?(?:경우|때))|다|네|대|답|음|예)"
    r"|지\s?(?:마|말|않)"
    r"|파종(?!용|기|상|판|트)|(?<![관안조욕중핵진])심(?:을|어|습|는|기)"
    r"|정식(?!용|\s?(?:발주|주문|으로|견적|계약))|쓸\s?(?:거|겁|건|예정|계획)|쓰려|행사(?!용)"
    # 「가지러 갑니다」는 그날 받겠다는 말이다
    r"|(?<![가-힣])(?<!러 )(?:가요|갑니다|갈\s?(?:거|겁|예정)|간다|다녀)|여행|출장"
)
_BEFORE_IT = re.compile(r"그\s?(?:이)?전(?:에|까지)(?!\s?(?:미리\s?)?(?:전화|연락))")
# 「1/2만」「2/3는」은 분수다
_FRACTION_NEXT = re.compile(r"\s?(?:만|은|는|씩|정도|로\s?나|나눠|나누|먼저|만큼|분량|나머지)")


def _said_dates(text: str) -> list[tuple[re.Match[str], bool]]:
    """글에 적힌 날짜 말과, 그것이 배송일을 말하는가."""
    found = []
    for m in _DATE_SAID.finditer(text):
        before, after = text[: m.start()], text[m.end() :]
        if (m["rel"] or m["vague"]) and (_GREET_BEFORE.search(before) or _GREET_AFTER.match(after)):
            continue
        clause_before = _CLAUSE_END.split(before)[-1]
        clause_after = _CLAUSE_END.split(after)[0]
        paid = bool(_PAID_AFTER.match(clause_after)) or (
            bool(re.search(_PAY_WORD, clause_before + clause_after))
            and not _DELIVER.search(clause_after)
            and not _DELIVER_LABEL.search(clause_before)
        )
        paid = paid or bool(_PAY_LABEL.search(clause_before))
        said = _OTHER_DAY.match(after)
        # 「내일모래⏎전화 주세요」의 전화는 따로 하는 부탁이다
        if said and "\n" in said[0] and re.search("전화|연락|통화", said[0]):
            said = None
        other = bool(said) and not _BEFORE_IT.search(after.split("\n")[0])
        past = bool(_PAST_BEFORE.search(before) or _PAST_AFTER.match(after) or other)
        found.append((m, not (past or paid or m["wk"] in ("지난", "저번"))))
    return found


def _date_end(text: str, m: re.Match[str]) -> int:
    """날짜 말의 끝 — 뒤에 붙인 요일까지."""
    numbered = m["mo"] or m["mrel"] or m["dd"] or m["sm"] or m["pm"]
    tail = _WEEKDAY_AFTER.match(text, m.end()) if numbered else None
    return tail.end() if tail else m.end()


def _calendar(year: int, month: int, day: int) -> date | None:
    year, month = year + (month - 1) // 12, (month - 1) % 12 + 1
    try:
        return date(year, month, day)
    except ValueError:
        return None


def _keeps_day(text: str, at: int) -> bool:
    """날 말에 붙여 쓴 말이 날을 바꾸지 않는가 — 붙여도 되는 말, 또는 통째로 보내 달라는 풀이말·
    때 말·품목 아닌 말(「와주세요」「발송」「바로」). 모르면 날짜를 묻는다."""
    if _AFTER_DAY.match(text, at):
        return True
    run = re.match(r"[가-힣]*", text[at:])[0]  # type: ignore[index]
    bare = _ON_NO_ITEM.fullmatch(run)
    tables = (_NO_ITEM_WORD, _WHEN_WORD, _SENTENCE, _ADVERBIAL)
    return any(t.fullmatch(run) for t in tables) or bool(bare and _NO_ITEM_WORD.fullmatch(bare[1]))


def _day_of(m: re.Match[str], base: date) -> date | None:
    """날짜 말이 가리키는 날. 하나로 못 정하면 None."""
    next_month = base.month + 1
    if word := m["rel"]:
        if word.endswith("모래") or not _keeps_day(m.string, m.end()):
            return None
        ahead = {"내일모레": 2, "낼모레": 2, "내일": 1, "낼": 1, "모레": 2, "글피": 3}
        return base + timedelta(days=ahead.get(word, 0))
    if word := m["off"]:
        count = re.match(r"\d*", word)[0]  # type: ignore[index]
        if word in _SPANS:
            return base + timedelta(days=_SPANS[word])
        weeks = "주" in word
        n = int(count) if count else (2 if word.startswith("두") else 1)
        return base + timedelta(days=n * (7 if weeks else 1))
    if m["wd"]:
        target, today = (_DAY[m["wd"]] - 1) % 7, base.weekday()
        if m["wk"] == "매":
            return None
        if m["wk"] in ("다음", "담", "차"):
            return base + timedelta(days=7 - today + target)
        if m["wk"] == "다다음":
            return base + timedelta(days=14 - today + target)
        if m["wk"] in ("이번", "금"):
            return base + timedelta(days=target - today)
        return base + timedelta(days=(target - today) % 7)
    if m["sm"] or m["pm"]:
        month, day = int(m["sm"] or m["pm"]), int(m["sd"] or m["pd"])
        found = [_calendar(base.year + i, month, day) for i in (0, 1)]
    elif m["mo"] or m["mrel"]:
        day = int(m["d"])
        month = int(m["mo"]) if m["mo"] else next_month - ("이번" in m["mrel"])
        if not 1 <= month <= (12 if m["mo"] else 13):
            return None
        if m["yr"]:
            digits = re.sub(r"\D", "", m["yr"])
            year = int(digits) % 100 + 2000 if digits else base.year + ("내년" in m["yr"])
            return _calendar(year, month, day)
        found = [_calendar(base.year + i, month, day) for i in ((0, 1) if m["mo"] else (0,))]
    elif m["dd"]:
        day = int(m["dd"])
        if m["drel"]:
            return _calendar(base.year, next_month - ("이번" in m["drel"]), day)
        found = [_calendar(base.year, base.month + i, day) for i in (0, 1, 2)]
    else:  # 기간·되풀이·때 말
        return None
    return next((d for d in found if d and d >= base), None)


def _off_day(text: str, m: re.Match[str]) -> bool:
    """적힌 날이 배송일이 아니거나 분수인가."""
    after = text[_date_end(text, m) :]
    half = re.search(r"(?:반반|절반)\s?\Z", text[: m.start()])
    if m["sm"] and int(m["sm"]) < int(m["sd"]) <= 10 and (_FRACTION_NEXT.match(after) or half):
        return True
    if _OFF_NEXT.match(after) or _BEFORE_IT.search(after.split("\n")[0]):
        return True
    clause = _CLAUSE_END.split(after)[0]
    for later in (_DATE_SAID.search(clause), _ASKS_DELIVERY.search(clause)):
        if later:
            clause = clause[: later.start()]
    return bool(_OFF_CLAUSE.search(clause))


def _delivery_day(text: str, m: re.Match[str], base: date) -> str:
    """배송일로 채울 날. 배송일이 아니거나, 지났거나, 60일보다 멀거나, 붙인 요일이 어긋나면 ""."""
    day = _day_of(m, base)
    if day is None or not 0 <= (day - base).days <= DATE_REACH or _off_day(text, m):
        return ""
    tail = _WEEKDAY_AFTER.match(text, m.end())
    weekday = tail and (tail["pw"] or tail["pw2"])
    if weekday and _date_end(text, m) > m.end() and day.weekday() != (_DAY[weekday] - 1) % 7:
        return ""
    return day.isoformat()


def _date_spans(text: str, base: str, delivery: str) -> list[slice]:
    """배송일 칸에 담긴 날짜 말의 자리."""
    if not delivery:
        return []
    start = date.fromisoformat(base)
    return [
        slice(m.start(), _date_end(text, m))
        for m, due in _said_dates(text)
        if due and _delivery_day(text, m, start) == delivery
    ]


def read_dates(text: str, base: str) -> list[tuple[str, str]]:
    """배송일을 말하는 날짜 말마다 (적힌 말, 그 날). 날을 못 정하면 그 날은 ""."""
    start = date.fromisoformat(base)
    text = _unmark(PHONE.sub(lambda m: "#" * len(m[0]), text))
    out = []
    covered = 0
    for m, due in _said_dates(text):
        if due and m.start() >= covered:
            covered = _date_end(text, m)
            out.append((text[m.start() : covered].strip(), _delivery_day(text, m, start)))
    return out


def _mask_dates(text: str) -> str:
    """날짜 말을 같은 길이로 가린다 — 그 안의 수는 수량이 아니다."""
    for m, _ in _said_dates(text):
        end = _date_end(text, m)
        text = text[: m.start()] + "#" * (end - m.start()) + text[end:]
    return text


_TAILS = r"(?:까지|쯤|에는|에|은|는|도|요|부터|전에|안에|이랑|랑|하고|이나)"
# 뒤에 다른 글자가 붙지 않을 때만 꼬리다(「전착제」의 「전」은 아니다)
_END_TAILS = (
    r"(?:이후|이전|사이|전|후|넘어서?|지나서?|빼고|제외하고|제외|말고|다음|경|중|에서|로|으로|만)"
)
_DATE_TAIL = re.compile(rf"{_TAILS}*(?:(?:\s?(?:{_END_TAILS}|{_TAILS}))+(?![가-힣]))?")


def _drop_dates(text: str) -> str:
    """날짜 말과 거기 붙은 조사를 빈칸으로 — 「초」「말까지」가 모르는 품목이 되지 않게."""
    for m, _ in reversed(_said_dates(text)):
        end = _DATE_TAIL.match(text, _date_end(text, m)).end()  # type: ignore[union-attr]
        text = text[: m.start()] + " " * (end - m.start()) + text[end:]
    return text


# 시각 말의 숫자(「3시 전에」「2~4시」)는 수량이 아니다(#277). 길이는 그대로 둔다.
_CLOCK = r"\d{1,2}시(?!간|트)(?:\s?\d{1,2}분|\s?반)?"
_CLOCK_FROM = rf"(?<!\d)(?:{_CLOCK}|\d{{1,2}})\s?(?:[~∼-]|에서|부터)\s?(?:(?:오전|오후)\s?)?"
_CLOCK_DUE = re.compile(
    rf"(?:{_CLOCK_FROM})?{_CLOCK}\s?(?:까지|전에|안에|쯤|중|이후|이전|넘어|지나|사이)"
    rf"|{_CLOCK_FROM}{_CLOCK}"
)
_HOUR = re.compile(r"(?<!\d)\d{1,2}시(?!간)")
# 때를 말한 토막(「내일 두시」「점심 이후」)은 품목이 아니다. 꼬리까지 지운다
_HOUR_SAID = (
    r"(?:\d{1,2}|한|두|세|네|다섯|여섯|일곱|여덟|아홉|열|열\s?한|열\s?두)\s?시(?!간|트|루|키|험|작)"
)
_DAY_PART = r"(?:오전|오후|새벽|아침|점심|저녁|낮|밤)"
_TIME_SAID = re.compile(
    rf"(?<![가-힣])(?:{_DAY_PART}\s?)?(?:(?<!\d)\d{{1,2}}\s?[~∼-]\s?)?{_HOUR_SAID}"
    rf"(?:\s?\d{{1,2}}분|\s?반)?(?:\s?(?:{_END_TAILS}|{_TAILS}|[~∼-]))*(?![가-힣])"
    rf"|(?<![가-힣]){_DAY_PART}(?:\s?(?:이후|이전|전|후|쯤|까지|사이))+(?:{_TAILS}|로)*(?![가-힣])"
)


def _mask_times(text: str) -> str:
    return _CLOCK_DUE.sub(lambda m: "#" * len(m[0]), _mask_dates(text))


# 길 이름·지번. 「추가로」「탕비실로」처럼 때·곳을 가리키는 「…로」는 길이 아니다
_ADDRESS_NO = re.compile(
    r"(?<![가-힣\d])(?:(?P<road>[가-힣\d]*[가-힣]{2}(?:(?<!으)로|길))\s?"
    r"(?:\d+번?길\s?)?\d+(?:-\d+)?"
    r"|(?P<village>[가-힣]{2,}리)\s?(?:산\s?)?\d+(?:-\d+)?)(?![-\d])"
)
_NOT_ROAD = re.compile(
    r"(?:추가|별도|하우스|창고|농장|회사|학교|교회|센터|마트|가게|번호|주소|종류"
    r"|[실팀부점관장걸거차]|[번던한말난]대)로$"
)


def _mask_address(ref: Reference | None, text: str, whole: bool = False) -> str:
    """길 번호·지번의 숫자를 가린다(길이는 그대로). 뒤에 아는 단위가 오면 수량이다.
    `whole` 이면 주소를 통째로 지운다 — 남은 낱말을 품목으로 보지 않게."""

    def mask(m: re.Match[str]) -> str:
        word = m["road"] or m["village"]
        if m["road"] and _NOT_ROAD.search(word):
            return m[0]
        if ref and find_aliases(ref, word.removesuffix("로")):  # 「상토로 10」
            return m[0]
        after = _after_number(ref, m.string[m.end() :])
        if after and after.name and after.listed:
            return m[0]
        return " " * len(m[0]) if whole else re.sub(r"\d", "#", m[0])

    return _ADDRESS_NO.sub(mask, text)


_BUILDING = re.compile(rf"동(?:{_TAILS}|이|이에요|입니다)*(?![가-힣])")


def _digits(
    ref: Reference | None, text: str, start: int, stop: int
) -> tuple[Number, _Unit, int] | None:
    """`text[start:stop]` 의 수가 수량이면 (값, 단위, 끝 자리), 아니면 None."""
    # 「107동이」는 건물 번호다
    if stop - start >= 3 and _BUILDING.match(text, stop) and "동" not in (ref.units if ref else {}):
        return None
    after = _after_number(ref, text[stop:])
    if times := _TIMES.match(text, start):
        # 「2x15EA」는 「x15EA」를 단위로 남겨 막고, 단위 없는 「90x120」은 치수다
        stop2 = times.end()
        after = _after_number(ref, text[stop2:])
        if after is None or after.name is None:
            return None
        end = stop2 + after.size
        return number(text[start:stop].replace(",", "")), _Unit(text[stop:end], 0, False), end
    if after is None:
        return None
    written = text[stop : stop + after.size]
    spaced, word = written.startswith(" "), written.lstrip()
    known = after.listed or word in _WRITTEN or word.casefold() in _LATIN
    # 「A4」는 아니고 「USB3EA」·「20kg3포」는 맞다(#321)
    if _part_of_word(text[:start]) and not (after.name and known and not spaced):
        return None
    # 단위 없는 소수(「0.7」「0.7 검정」)는 규격이다
    if "." in text[start:stop] and (after.name is None or (spaced and not known)):
        return None
    return number(text[start:stop].replace(",", "")), after, stop + after.size


def find_qtys(text: str, ref: Reference | None = None) -> list[Qty]:
    out = []
    # 전화번호의 숫자는 수량이 아니다(#229). 길이는 그대로 둔다.
    masked = PHONE.sub(lambda m: "#" * len(m[0]), text)
    masked = _mask_times(_unmark(masked))
    masked = _mask_address(ref, masked)
    masked = _mask_item_numbers(ref, masked)  # 전화·기한을 먼저 가려야 「뒤의 수」에 안 든다
    units = ref.units if ref else {}
    done = 0  # 앞 수량이 먹은 자리(「1천개」의 천개, 「2x15」의 15)
    for m in _qty_pattern(frozenset(units)).finditer(masked):
        if m.start() < done:
            continue
        unit: str | None = None
        listed = True
        if m[1] is not None:
            if times := _TIMES.match(masked, m.start(1)):
                done = times.end()
            if not (found := _digits(ref, masked, m.start(1), m.end(1))):
                continue
            value, after, end = found
            unit, listed = after.name, after.listed
        elif m[4] is not None:
            value, end = _sino(m[4].replace(" ", "")), m.end()
            if _estimate(masked, m.start(), value, _SINO):
                continue
            unit = units.get(m[5]) or UNIT_ALIAS[m[5]]
        else:
            number, group = (m[2], 3) if m[2] is not None else (m[6], 7)
            value, unit_raw, end = _native(number), m[group], m.end()
            if _estimate(masked, m.start(), value, _NATIVE_ONES):
                continue
            # 「두 포기」를 「두 포」로 읽지 않는다. 목록 밖 낱말은 뒤 말까지 맞아야 단위다
            longer = _LONGER.match(masked, m.start(group))
            if longer and len(longer[0]) > len(unit_raw) and _follows(ref, masked[longer.end() :]):
                unit_raw, end = longer[0], longer.end()
            elif group == 7 and not _follows(ref, masked[end:]):
                continue
            # 단가표에 그 이름이 있으면 그 표기, 없으면 고정 목록의 이름
            name = units.get(unit_raw.casefold()) or UNIT_ALIAS.get(unit_raw)
            unit, listed = name or unit_raw, name is not None
        if not value:
            continue
        if half := _HALF.match(masked, end):
            end = half.end()
            unit, listed = f"{unit or ''}{half[0]}".strip(), False
        done = max(done, end)
        out.append(Qty(value, unit, masked[m.start() : end].strip(), m.start(), end, listed))
    return out


# ── 품목 ─────────────────────────────────────────────────────────────────────────────────


def find_aliases(ref: Reference, text: str) -> list[str]:
    rest = norm(text)
    codes: list[str] = []
    # 같은 말을 쓰는 품목이 여럿이면(규격만 다른 이름) 모두 후보다.
    words: dict[str, list[str]] = {}
    for alias in ref.aliases:
        words.setdefault(alias.word, []).append(alias.code)
    for word, found in words.items():
        if word in rest:
            codes += [c for c in found if c not in codes]
            rest = "§".join(rest.split(word))
    return codes


@dataclass(frozen=True)
class ItemPick:
    code: str | None
    cands: list[str]
    reason: str


def resolve_item(ref: Reference, text: str) -> ItemPick:
    codes = find_aliases(ref, text)
    if len(codes) == 1:
        return ItemPick(codes[0], [], "")
    if len(codes) > 1:
        return ItemPick(None, codes, f"품목이 여러 개 걸림({'·'.join(codes)})")
    t = str(text).strip()
    for v in ref.vague:
        found = v.regex.search(t)
        if found:
            word = found[0]
            phrase_match = re.search(rf"[가-힣]*\s?{re.escape(word)}[가-힣]*", t)
            phrase = (phrase_match[0] if phrase_match else word).strip()
            return ItemPick(None, list(v.candidates), f"「{phrase}」 — {v.why}")
    return ItemPick(None, [], f"「{t}」 — 단가표에서 찾지 못함" if t else "품목 이름이 없음")


# ── 시간·내릴 곳 ──────────────────────────────────────────────────────────────────────────

_NOTES = [
    re.compile(
        r"(오늘|내일|모레|글피|이번 ?주|다음 ?주|[월화수목금토일]요일|[월화수목금토일]욜)\s*"
        r"(오전|오후|아침|저녁|점심)?\s*(중|까지|전에|안에|에)?\s*(꼭)?"
    ),
    re.compile(r"(오전|오후|아침|저녁|점심)\s*(\d{1,2}시)?\s*(중|까지|전에|쯤)?"),
    re.compile(r"(\d{1,2}월\s?)?\d{1,2}일\s?(까지|전에|안에|중)"),
    re.compile(r"\d{1,2}시\s*(까지|전에|쯤|이전|이후)?"),
    re.compile(r"급하진 ?않(음|아|아요)?|급해(요)?|급함|급히"),
    re.compile(r"[가-힣]+\s*(앞|옆|뒤)에"),
    re.compile(r"(밭|하우스|창고|논|마을회관|회관|집)(으로|앞으로)"),
]
_DAY = {"일": 0, "월": 1, "화": 2, "수": 3, "목": 4, "금": 5, "토": 6}


# 「내일모래」는 「내일」「모래」로 갈려 읽히지 않게 통째로 다룬다
_TWO_DAYS = re.compile(rf"(?:내일|낼)모래(?:{_TAILS})*")


def _without_asked_day(line: str) -> str:
    """배송일로 말한 「내일모래」를 같은 길이로 가린다 — 고른 날과 어긋날 수 있어 비고에 옮기지
    않는다. 돈·날씨처럼 다른 일의 날은 글대로 남긴다."""
    spans = []
    for m, due in _said_dates(line):
        said = _TWO_DAYS.match(line, m.start())
        if not said or not due or _off_day(line, m):
            continue
        rest = _CLAUSE_END.split(line[said.end() :])[0]
        when = (_WHEN_WORD, _ASKING_WORD, _FILLER)
        asked = _DELIVER.search(rest) or _ORDERING.search(rest) or find_qtys(rest)
        if asked or all(any(t.fullmatch(w) for t in when) for w in rest.split()):
            spans.append(said.span())
    return _blank(line, spans, " ")


def extract_note(text: str) -> str:
    return ", ".join(h[0] for h in _note_hits(text))


def _note_hits(text: str) -> list[tuple[str, int, int]]:
    """`extract_note` 가 뽑는 때·곳 말과 그 자리."""
    hits: list[tuple[str, int, int]] = []
    two_days = [m.span() for m in _TWO_DAYS.finditer(text)]  # 반으로 갈라 뽑지 않는다
    for regex in _NOTES:
        for m in regex.finditer(text):
            s = m[0].strip()
            taken = [(start, end) for _, start, end in hits] + two_days
            if s and not any(start <= m.start() < end for start, end in taken):
                hits.append((s, m.start(), m.end()))
    hits.sort(key=lambda h: h[1])
    return hits


# 인사·맺음말·서명(#367). 한 줄이 이름과 아래 말·기호로만 되면 비고에 옮기지 않는다.
# 뜻이 남는 말(「전화」「연락」 한 낱말, 「더」)은 넣지 않는다.
_SMALL_TALK = (
    r"안녕히\s?(?:계세요|계십시오|가세요)|안녕(?:하세요|하십니까|하셨어요)?|알겠습니다",
    r"(?:감사|고맙)(?:합니다|해요|드립니다|드려요|습니다)",
    r"(?:수고|고생)\s?(?:많(?:으세요|으십니다|으셨습니다|으셨어요)|"
    r"(?:하)?(?:세요|셔요|십니다|셨습니다|셨어요))",
    r"(?:좋은|즐거운)\s?(?:하루|주말|아침|저녁|오후|한\s?주)"
    r"(?:\s?(?:되세요|보내세요|되십시오)|입니다)?",
    r"(?:잘\s?)?부탁(?:드립니다|드려요|드릴게요|해요|합니다|드림)?",
    rf"(?:{_ORDER_WORDS})(?:합니다|해요|드립니다|드려요|이요|요|입니다|할게요|드릴게요)?",
    r"연락(?:드립니다|드려요|합니다)|보내\s?(?:주세요|주십시오)",
    r"확인|배송|항상|늘|아래(?:와\s?같이)?|다음과\s?같이|이상|좀",
    r"(?:사장|담당자|실장|과장|대리|부장|차장|팀장|사원|주임|이사|점장|소장|원장)(?:님)?",
    r"입니다|드림|올림|배상|님|네|넵|예",
)
# 말 하나씩 되짚지 않고 먹는다 — 긴 줄에서 조합이 터지지 않게
_ONLY_SMALL_TALK = re.compile(rf"(?>{'|'.join(_SMALL_TALK)}|[^0-9A-Za-z가-힣])*+")
# 서명의 전화·메일·누리집. 앞에 붙은 이름표까지
_CONTACT = re.compile(
    r"(?:(?<![가-힣A-Za-z])(?:tel|mobile|phone|h\.?p|fax|e-?mail|[tfm]|전화|휴대폰|핸드폰|연락처|"
    r"팩스|이메일|홈페이지)\s*[.:)]?\s*)?"
    r"(?:(?:https?://|www\.)\S+|[\w.+-]+@[\w-]+(?:\.[\w-]+)+|(?P<phone>(?<!\d)0\d{1,2}[\s.)-]?"
    r"\d{3,4}[\s.-]?\d{4}(?!\d)))",
    re.IGNORECASE,
)
# 번호에 붙은 조사까지 — 「…5678로 전화주세요」의 「로」는 품목이 아니다
_CONTACT_SAID = re.compile(
    _CONTACT.pattern + r"(?:\s?(?:으로|로|이요|이에요|예요|요|번)(?![가-힣]))?", re.IGNORECASE
)
# 메신저가 글 대신 남기는 줄
_PLACEHOLDER = re.compile(r"이모티콘|동영상|음성메시지|사진(?:\s?\d+장)?|삭제된 메시지입니다\.?")


def _phones(text: str) -> set[str]:
    return {re.sub(r"\D", "", m["phone"]) for m in _CONTACT.finditer(text) if m["phone"]}


def _small_talk(line: str, names: Sequence[str], phones: set[str]) -> bool:
    """인사·맺음말·서명·자리표시뿐인 줄. 애매하면 아니라고 본다(남긴다). `phones`=거래처 장부 번호.

    장부에 없는 번호는 받는 사람 것일 수 있어 서명으로 지우지 않는다(#374).
    """
    if _PLACEHOLDER.fullmatch(line):
        return True
    rest = _CONTACT.sub(lambda m: " " if _phones(m[0]) <= phones else m[0], line)
    contact = rest != line
    named = False
    for name in sorted(filter(None, names), key=len, reverse=True):
        named = named or name in rest
        rest = rest.replace(name, " ")
    if contact:
        # 연락처와 이름뿐이어야 서명이다. 다른 말이 함께면 그 번호를 쓸 일이 있다(#370)
        return not re.search(r"[0-9A-Za-z가-힣]", rest)
    # 거래처·사람 이름에 보내 달라는 말이 붙으면 갈 곳이다(#370)
    if named and re.search(r"배송|보내\s?(?:주세요|주십시오)", rest):
        return False
    return bool(_ONLY_SMALL_TALK.fullmatch(rest))


def _party_names(ref: Reference, sender: str, text: str, code: str | None) -> list[str]:
    """서명에 쓸 만한 이름: 보낸 사람·글 안 거래처·고른 거래처와 그 담당자."""
    buyer = ref.customer(code)
    names = [sender, *(c.base for c in names_in(ref, text))]
    names += [c.contact for c in ref.customers if c.contact in text]
    return names + ([buyer.name, buyer.base, buyer.contact] if buyer else [])


def order_note(
    ref: Reference,
    text: str,
    names: Sequence[str],
    phones: set[str],
    lines: Sequence[Line] = (),
    when: tuple[str, str] = ("", ""),
) -> str:
    """비고 초깃값. 품목 줄에서는 때·곳 말을 뽑고 어느 칸에도 못 들어간 글을 덧붙인다(#335).
    품목 없는 줄의 부탁은 통째로 옮긴다(#365)."""
    used: list[str] = []
    asked: list[str] = []
    rest: list[str] = []
    for line in (raw.strip() for raw in RE_PHOTO.sub("", text).split("\n")):
        said = _without_asked_day(line)
        bare = line
        for span in reversed(_date_spans(line, *when)):
            bare = bare[: span.start] + " " + bare[span.stop :]
        # 흐린 말(「비닐」)만 걸린 줄은 부탁일 수 있어 품목 줄로 치지 않는다
        known = find_aliases(ref, line)
        if find_qtys(line, ref) or known:
            used.append(said)
            covering = [x for x in lines if x.raw and x.raw in line]
            if known or any(x.code for x in covering):
                rest.append(_unplaced(ref, said, names, phones, covering, when))
            # 아는 품목이 없는 줄은 빈 품목 줄로 막혀 보인다. 줄도 안 생겼으면 통째로 남긴다
            elif lines and not covering and not _small_talk(line, names, phones):
                asked.append(said)
        elif not (bare != line and _DATE_ONLY.fullmatch(bare)) and not _small_talk(
            line, names, phones
        ):
            asked.append(said)
    parts = [extract_note("\n".join(used)), *rest, *asked]
    return " / ".join(filter(None, (" ".join(part.split()) for part in parts)))


def _said_note(text: str) -> str:
    """변경·문의 글의 비고."""
    return extract_note("\n".join(map(_without_asked_day, text.split("\n"))))


def keep_dropped(draft: Draft, dropped: Sequence[Line], ref: Reference | None = None) -> None:
    """사람이 뺀 줄의 원문은 「뺀 줄: …」로 비고 끝에 싣는다 — 어떤 꼴이든 잃지 않는다(#374).

    글 줄의 다른 품목이 남으면 뺀 조각만 적는다(줄 전체는 남는 줄의 「받은 품목 글」에 있다).
    """
    kept = {line.line_text for line in draft.lines}
    cut = [
        _without_kept(ref, draft, line)
        if line.line_text in kept
        else (line.line_text or line.raw, "")
        for line in dropped
    ]
    # 누구 것인지 모르는 옆말은 「뺀 줄:」 앞에 둔다 — 뒤에 이으면 뺀 품목의 말로 읽힌다
    parts = [aside for _, aside in cut] + [f"뺀 줄: {text}" for text, _ in cut if text]
    for part in dict.fromkeys(filter(None, parts)):
        if f" / {part} / " not in f" / {draft.note} / ":
            draft.note = " / ".join(filter(None, [draft.note, part]))


def _without_kept(ref: Reference | None, draft: Draft, dropped: Line) -> tuple[str, str]:
    """(뺀 품목의 글, 누구 것인지 모르는 옆말).
    뺀 품목과 남는 품목이 한 조각이면 남는 품목의 「이름 수량」만 잘라 낸 나머지(#423).

    남는 품목마다 그 자리가 꼭 하나로 짚이지 않거나, 수량 바로 뒤에 조사·말이 붙어 있으면
    어느 품목의 말인지 몰라 조각 전체를 돌려준다.
    """
    raw = dropped.raw
    mates = [x for x in draft.lines if (x.raw, x.line_text) == (raw, dropped.line_text)]
    if ref is None or not mates:
        return raw, ""
    buyer = ref.customer(draft.customer.code)
    own = {buyer.name, buyer.base, buyer.contact} if buyer else set()
    names = {a.word for a in ref.aliases}
    qtys = find_qtys(raw, ref)
    cuts: list[tuple[int, int]] = []
    for line in mates:
        # 사람이 코드를 고쳤을 수 있어 원문 낱말의 이름으로 짚는다 — 수량이 같은 품목을 가린다
        item = norm(line.item)
        mine = max((n for n in names if item.endswith(n)), key=len, default="")
        found = []
        for q in qtys:
            if (q.value, q.unit) != (line.qty_raw, line.unit_raw):
                continue
            words = list(re.finditer(r"\S+", raw[: q.index]))
            for i, word in enumerate(words):  # 가장 긴 품목 이름부터
                if (name := norm(raw[word.start() : q.index])) in names:
                    # 조각 앞머리의 거래처 이름은 그 줄의 거래처 칸에 있다
                    lead = all(w[0] in own for w in words[:i])
                    if name == mine:
                        found.append((0 if lead else word.start(), q.end))
                    break
        if len(found) != 1 or raw[found[0][1] :][:1].strip():
            return raw, ""
        cuts += found
    left, done = [], 0
    for start, end in sorted(cuts):
        if start < done:
            return raw, ""
        left.append(raw[done:start].strip())
        done = end
    left.append(raw[done:].strip())
    rest = list(filter(None, left))
    # 남은 글을 이어 붙이지 않는다 — 원문 한 덩이일 때만 뺀 품목의 글로 본다
    if len(rest) == 1 and dropped.item and dropped.item in rest[0]:
        # 뺀 품목과 남는 품목 사이에 띄어 쓴 말(「편옥자네」)은 누구 것인지 몰라 따로 적는다
        if rest[0] == left[0]:
            for q in find_qtys(rest[0], ref):
                tail = rest[0][q.end :]
                said = (q.value, q.unit) == (dropped.qty_raw, dropped.unit_raw)
                if said and tail[:1].isspace() and not _FILLER.fullmatch(tail.strip()):
                    return rest[0][: q.end], tail.strip()
        return rest[0], ""
    return raw, ""


DATE_GUESSED = "날짜 말이 없어 다음날로 채움"
DATE_REACH = 60  # 이보다 먼 날은 지난 날짜를 적은 것으로 본다(#338)


def delivery_from(text: str, base: str) -> tuple[str, str, list[Ask]]:
    """(배송일, 까닭, 물음). 날짜 말이 없을 때만 다음날로 채운다. 못 읽었거나 서로 다른 날이면
    비워 두고 묻는다(#338·#303)."""
    said = read_dates(text, base)
    if not said:
        return add_days(base, 1), DATE_GUESSED, []
    days: dict[str, str] = {}  # 날 → 처음 적은 말
    unread = []
    for word, day in said:
        if day:
            days.setdefault(day, word)
        else:
            unread.append(word)
    if unread or len(days) > 1:
        return "", "", [Ask("date", [*days.values(), *dict.fromkeys(unread)], list(days))]
    [(day, word)] = days.items()
    weekday = re.fullmatch(rf"({_WD})(?:요일|욜)", word)
    if weekday and day == base:
        return day, f"{weekday[1]}요일이 받은 날이라 오늘로 채움 — 다음 주면 고치세요", []
    return day, "", []


def dated(text: str, base: str) -> str:
    """상대 날짜 낱말 곁에 받은 날 기준 실제 날짜를 붙인다 — `내일` → `내일(4/15)`."""
    try:
        start = date.fromisoformat(base)
    except ValueError:
        return text
    for m, _ in reversed(_said_dates(text)):
        # 지난주·다다음 주·매주는 받은 날 기준으로 못 박지 않는다. 이미 붙은 날짜는 그대로
        if not (m["rel"] or m["wd"]) or m["wk"] in ("다다음", "지난", "저번", "매"):
            continue
        day = _day_of(m, start)
        if day and not text[m.end() :].lstrip().startswith("("):
            text = f"{text[: m.end()]}({md(day.isoformat())}){text[m.end() :]}"
    return text


# ── 카톡 붙여넣기 정리(PC 카톡 복사 형식) ─────────────────────────────────────────────────

_DATE_LINE = re.compile(r"^-+\s*(\d{4})년 (\d{1,2})월 (\d{1,2})일.*-+\s*$")
_HEAD = re.compile(r"^\[([^\]]+)\]\s*\[(오전|오후)\s*(\d{1,2}):(\d{2})\]\s?")
_HEAD_MOBILE = re.compile(
    r"^(\d{4})\.\s?(\d{1,2})\.\s?(\d{1,2})\.?\s(오전|오후)\s(\d{1,2}):(\d{2}),\s*([^:]+?)\s:\s?"
)
# 시각 없는 `[이름] 글` 꼴(손으로 옮겨 적은 대화). [사진]·[이미지] 자리표시는 이름이 아니다.
_HEAD_NAME = re.compile(r"^\[(?!사진|이미지)([^\[\]]{1,20})\]\s+(?=\S)")


def _to24(ap: str, h: str, mi: str) -> str:
    hh = int(h) % 12 + (12 if ap == "오후" else 0)
    return f"{hh:02d}:{mi}"


@dataclass(frozen=True)
class Pasted:
    text: str
    sender: str | None
    senders: list[str]
    date: str | None
    time: str | None


def clean_paste(raw: str) -> Pasted:
    senders: list[str] = []
    day = time = None
    body: list[str] = []
    for line in (raw or "").replace("\r", "").split("\n"):
        if m := _DATE_LINE.match(line):
            day = f"{m[1]}-{int(m[2]):02d}-{int(m[3]):02d}"
            continue
        if m := _HEAD.match(line):
            senders.append(m[1].strip())
            time = _to24(m[2], m[3], m[4])
            line = line[len(m[0]) :]
        elif m := _HEAD_MOBILE.match(line):
            day = f"{m[1]}-{int(m[2]):02d}-{int(m[3]):02d}"
            time = _to24(m[4], m[5], m[6])
            senders.append(m[7].strip())
            line = line[len(m[0]) :]
        elif m := _HEAD_NAME.match(line):
            senders.append(m[1].strip())
            line = line[len(m[0]) :]
        line = re.sub(r"^>\s?", "", line)
        if line.strip():
            body.append(line.strip())
    uniq = list(dict.fromkeys(senders))
    return Pasted("\n".join(body), uniq[0] if uniq else None, uniq, day, time)


# ── 한 줄에 한 손님(#336) ─────────────────────────────────────────────────────────────────
# 줄마다 목록의 거래처 이름으로 시작할 때만 나눈다. 다른 손님이 섞였는데 확실하지 않으면 나누지 않고
# 묻는다 — 잘못 나누면 남의 주문이 섞여 나간다.

_HONORIFIC = re.compile(
    r"(?:(?:님|씨|사장님?|어르신|이장님?|반장님?|여사님?|댁|네)"
    r"|[^\S\n](?:님|씨(?!앗)|사장님?|어르신|이장님?|반장님?|여사님?))*"
)
_ABOUT = re.compile(  # 소개·견줌 — 그 손님의 주문이 아니다
    r"\s?(?:의\s)?(?:소개|말씀|처럼|(?:것|거|꺼)?\s?(?:이?랑|하고|과|와)\s?(?:같|똑같|비슷))"
)
_SAME = re.compile(r"같은\s?(?:걸|거|것|수량|양)|같게|똑같|마찬가지|동일")  # 「편옥자도 같은 걸로」
_SELF = re.compile(r"\s?(?:이?요|이?예요|입니다|이에요|인데요?)(?![가-힣])")  # 보낸 이의 소개
_TOWARD = re.compile(  # 받는 곳·사람
    r"(?:한테|에게|께(?!서)|(?:으)?로(?![가-힣])|에(?![가-힣]))"
    r"|\s?(?:앞으로|편에|쪽|창고|집|밭|하우스|농장|앞|옆|주소|번지|전화|연락|번호|이름)"
)
_WHOSE = re.compile(  # 「편옥자 것도」「편옥자도」
    r"(?:도|은|는|이|가|의|만|랑|이랑|하고|과|와|께서)(?![가-힣])"
    r"|\s?(?:것|거|꺼|껀|몫)(?:도|은|는|만|이)?(?![가-힣])"
)
# 성과 이름에 쓰는 글자. 「지난번」「차광막」「감자씨」를 사람으로 읽지 않게 좁힌다
_SURNAME = (
    "[김이박최정강조윤장임한오서신권황안송전홍유고문양손배백허남심노하곽성차주우구민진나지엄채원천방공"
    "현함변염추도소석선설마길연위표명기반라왕금옥육인맹제모편]"
)
_GIVEN = (
    "[갑강건경관광교구국군권규균근금기길나남년다달대덕동두득라란람래련렬령례록룡리림린마만말매명모목묘무"
    "묵문미민배범별병보복봉분빈산삼상새샘서석선설섭성세소솔송수숙순술슬승식신실심아안애양억언여연열염"
    "엽영예옥온완왕요용우욱운웅원월유윤율은을음의이익인일임자작장재전점정종주준중지직진찬창채천철청초"
    "춘충치칠태택판팔평필하학한해행향혁현형혜호홍화환황회효훈휘흠흥희]"
)
# 목록에 없는 손님으로 보이는 줄 머리. 사장·과장 따위를 혼자 부르는 말은 받는 쪽(가게)이다
_STRANGER = re.compile(
    r"(?P<titled>(?:옆|아랫|윗|앞|뒷)집"
    r"|(?:[가-힣]{1,3}\s?)?(?:이장|반장)님?"
    rf"|(?:{_SURNAME}{_GIVEN}{{2}}|{_GIVEN}{{2}}|{_SURNAME})\s?씨"
    r"|(?!(?:네|예|아|저|그)\s)[가-힣]{1,3}\s?(?:어르신|여사님?|댁|사장님?)"
    r"|[가-힣]{2,4}님"
    r"|[가-힣]{2,6}네"
    r"|[가-힣]{2,10}(?:농원|농장|작목반|농협|조합|상회|농약사|종묘사|공선회|목장|과수원))"
    r"(?=$|[\s:,(\-])"
)
_ROLE = re.compile(  # 받는 쪽(가게)이나 배송 사람 — 손님이 아니다
    r"\S*(?:사장|담당자|담당|실장|과장|대리|부장|차장|팀장|사원|주임|이사|점장|소장|원장|기사|선생|고객|손)님"
)
# 호칭 없는 이름은 성 + 두 글자, 뒤에 아는 품목이 올 때만
_FULL_NAME = re.compile(rf"{_SURNAME}{_GIVEN}{{2}}(?=[\s:(\-])")
_NOT_A_NAME = re.compile(
    r"유기농|유기질|고구마|나머지|마지막|하우스|주차장|전산실|원장실|오늘은|내일은|주문은|배송은|"
    r"우선은|최대한|모두다|신청분|오이씨|차주분|육묘판|"
    r"\S+(?:로|에|엔|랑|만|게|서|용|산)"
)
_ROW_LEAD = re.compile(r"[\s;\-–*•·>]*")
_SEGMENTS = re.compile(r",(?!\d{3})|[;/]|(?<!\d)·|·(?!\d)|그리고")


def _ordered(ref: Reference, text: str) -> bool:
    """품목이나 단위 붙은 수량이 있는 글."""
    text = PHONE.sub(" ", text)
    return bool(find_aliases(ref, text)) or any(q.unit and q.listed for q in find_qtys(text, ref))


def _says_more(ref: Reference, text: str) -> bool:
    """이름 뒤에 인사·서명·담당자 이름·때 말 밖의 것이 있는가."""
    bare = _drop_dates(PHONE.sub(" ", text))
    for c in ref.customers:
        bare = bare.replace(c.contact, " ") if c.contact else bare
    return _ordered(ref, text) or not (_SIGNED.search(text) or _FILLER.fullmatch(bare))


def _listed_pattern(ref: Reference) -> re.Pattern[str]:
    names = {n for c in ref.customers for n in (c.name, c.base) if n}
    words = "|".join(map(re.escape, sorted(names, key=lambda n: (-len(n), n))))
    return re.compile(rf"(?<![가-힣A-Za-z])(?:{words or '(?!)'})")


def _mentions(listed: re.Pattern[str], text: str) -> list[tuple[re.Match[str], str]]:
    """(목록 이름이 적힌 자리, 그 뒤의 말이 가리키는 것: own·self·to·whose·about)."""
    out = []
    for m in listed.finditer(text):
        rest = text[m.end() :]
        honorific = _HONORIFIC.match(rest)
        rest = rest[honorific.end() :] if honorific else rest
        for kind, pattern in (("about", _ABOUT), ("self", _SELF), ("to", _TOWARD)):
            if pattern.match(rest):
                out.append((m, kind))
                break
        else:
            if _WHOSE.match(rest):
                out.append((m, "whose"))
            elif not re.match(r"[가-힣A-Za-z]", rest):
                out.append((m, "own"))
    return out


def _stranger(ref: Reference, text: str) -> tuple[str, str]:
    """(목록에 없는 손님으로 보이는 줄 머리, 나머지). 없으면 빈 이름."""
    contacts = {c.contact for c in ref.customers if c.contact and c.contact != c.name}
    heads = {c.name.split()[0] for c in ref.customers if len(c.name.split()) > 1}
    for word in sorted(contacts | heads, key=len, reverse=True):
        if re.match(rf"{re.escape(word)}(?![가-힣])", text):
            return word, text[len(word) :]
    found = _STRANGER.match(text)
    full = None if found else _FULL_NAME.match(text)
    m = found or full
    if not m:
        return "", text
    word, rest = m[0], text[m.end() :]
    if (
        _ROLE.fullmatch(word)
        or _SIGNED.search(text)
        or _names_item(ref, word)
        or any(p in word for x in ref.products for p in x.name.split() if len(p) > 1)
    ):
        return "", text
    if full and (
        any(
            p.fullmatch(word) for p in (_NOT_A_NAME, _MODIFIER, _ASKING_WORD, _WHEN_WORD, _NOT_ITEM)
        )
        or not (find_aliases(ref, rest) or any(v.regex.search(rest) for v in ref.vague))
    ):
        return "", text
    return word, rest


@dataclass(frozen=True)
class _Row:
    owner: str  # 줄 머리의 목록 거래처 — 여기서 새 손님 줄이 시작한다
    others: list[str]  # 줄 머리 말고 주문을 가진 이름
    named: bool  # 목록 거래처 이름이 있다
    ordered: bool
    says: bool  # 줄 머리 손님이 이름 뒤에 말을 적었다
    anon: bool  # 이름 없는 주문이 다른 손님 이름 앞에 있다


def _row(ref: Reference, listed: re.Pattern[str], line: str, loose: bool) -> _Row:
    text = line[len(_ROW_LEAD.match(line)[0]) :]  # type: ignore[index]
    owner, others, says, anon = "", [], False, False
    for i, segment in enumerate(_SEGMENTS.split(text)):
        segment = segment.strip()
        found = _mentions(listed, segment)
        if not found:
            name, rest = _stranger(ref, segment)
            if name and _ordered(ref, rest):
                others.append(name)
                anon = anon or loose
            elif _ordered(ref, segment):
                loose = loose or not owner
            continue
        ends = [m.start() for m, _ in found[1:]] + [len(segment)]
        for k, ((m, kind), end) in enumerate(zip(found, ends, strict=True)):
            if kind == "about":
                continue
            before = k == 0 and _ordered(ref, segment[: m.start()])
            after = segment[m.end() : end]
            if i == 0 and k == 0 and m.start() == 0 and kind == "own":
                owner, says = m[0], _says_more(ref, after)
                anon = anon or (says and loose)
            elif before or _ordered(ref, after) or (kind == "whose" and _SAME.search(after)):
                others.append(m[0])
                anon = anon or (loose and not before) or (before and _ordered(ref, after))
    return _Row(
        owner,
        [n for n in others if n != owner],
        any(kind != "about" for _, kind in _mentions(listed, text)),
        _ordered(ref, text),
        says,
        anon,
    )


def _rows(ref: Reference, text: str) -> list[_Row]:
    listed = _listed_pattern(ref)
    out: list[_Row] = []
    loose = False
    for line in filter(str.strip, _unmark(text).split("\n")):
        if _DATE_LINE.match(line):
            line = ""
        row = _row(ref, listed, line, loose)
        out.append(row)
        loose = loose or (row.ordered and not row.owner and not row.others)
        loose = loose and not (row.owner or row.others)
    return out


def mixed_owners(ref: Reference, text: str) -> list[str]:
    """한 건에 손님이 둘 이상으로 보일 때 그 이름들. 아니면 빈 것."""
    rows = _rows(ref, text)
    found: list[str] = []
    anon = False
    for i, row in enumerate(rows):
        if row.owner:
            rest = rows[i + 1 :]
            end = next((k for k, x in enumerate(rest) if x.owner), len(rest))
            below = any(x.ordered and not x.others for x in rest[:end])
            if row.says or below:
                found.append(row.owner)
                anon = anon or (below and any(x.ordered and not x.owner for x in rows[:i]))
        found += row.others
        anon = anon or row.anon
    names = list(dict.fromkeys(found))
    return names if len(names) + anon > 1 else []


def _split_rows(ref: Reference, block: str) -> list[str]:
    """줄 머리의 거래처마다 나눈다(같은 손님은 한 건). 앞뒤의 함께 쓰는 줄은 건마다 싣는다.
    하나라도 확실하지 않으면 그대로 둔다."""
    lines = [x for x in block.split("\n") if x.strip()]
    rows = _rows(ref, block)
    starts = [i for i, row in enumerate(rows) if row.owner]
    if len({rows[i].owner for i in starts}) < 2 or any(row.others for row in rows):
        return [block]
    end = len(rows)
    while end - 1 > starts[-1] and not rows[end - 1].ordered:
        end -= 1
    head, tail = lines[: starts[0]], lines[end:]
    if any(x.ordered or x.named for x in (*rows[: starts[0]], *rows[end:])):
        return [block]
    parts: dict[str, list[str]] = {}
    ordered: dict[str, bool] = {}
    for start, stop in zip(starts, [*starts[1:], end], strict=True):
        owner = rows[start].owner
        parts.setdefault(owner, []).extend(lines[start:stop])
        ordered[owner] = ordered.get(owner, False) or any(x.ordered for x in rows[start:stop])
    # 앞 손님이 제 날짜를 적었는데 끝에 날짜 말이 또 있으면 누구 것인지 모른다
    own_days = any(_said_dates(x) for x in lines[starts[0] : starts[-1]])
    if not all(ordered.values()) or (own_days and any(_said_dates(x) for x in tail)):
        return [block]
    return ["\n".join([*head, *got, *tail]) for got in parts.values()]


def _split_blocks(raw: str, ref: Reference) -> list[str]:
    """머리줄 없는 붙여넣기: 빈 줄로 나뉜 문단 가운데 앞 문자와 다른 거래처 이름(목록 그대로, 또는
    목록에 없는 손님으로 시작하는 주문 문단)이 있는 문단에서 새 문자가 시작한다. 이름 없는 문단은
    앞 문자에 붙는다(한 문자 안의 빈 줄). 그 안에서 줄마다 손님이 다르면 더 나눈다."""
    groups: list[tuple[frozenset[str], list[str]]] = []
    for block in re.split(r"\n[ \t]*\n", raw.strip()):
        names = frozenset(c.name for c in names_in(ref, block))
        if not names:
            head = _ROW_LEAD.match(first := _unmark(block).split("\n")[0])
            stranger, rest = _stranger(ref, first[head.end() :] if head else first)
            if stranger and _ordered(ref, rest):
                names = frozenset({stranger})
        if groups and not (names and groups[-1][0] and names != groups[-1][0]):
            key, blocks = groups[-1]
            groups[-1] = (key or names, [*blocks, block])
        else:
            groups.append((names, [block]))
    joined = [raw] if len(groups) < 2 else ["\n\n".join(blocks) for _, blocks in groups]
    return [part for block in joined for part in _split_rows(ref, block)]


def split_paste(raw: str, ref: Reference | None = None) -> list[str]:
    """여러 메시지를 보낸 사람·시각으로 나눈다. 같은 사람이 10분 안에 이어 보낸 것은 하나.
    시각 없는 `[이름] 글` 꼴은 이름이 바뀌는 줄에서 나눈다.

    보낸 사람 머리줄이 없으면(문자 복사) `ref` 의 거래처 이름으로 빈 줄 문단을 나눈다.
    """

    @dataclass
    class Chunk:
        who: str
        minute: int
        header: str
        lines: list[str]

    raw = (raw or "").replace("\r", "")  # 브라우저 붙여넣기는 \r\n
    chunks: list[Chunk] = []
    header = ""
    cur: Chunk | None = None
    for line in raw.split("\n"):
        if _DATE_LINE.match(line):
            header, cur = line, None
            continue
        if m := _HEAD.match(line):
            minute = int(_to24(m[2], m[3], m[4])[:2]) * 60 + int(m[4])
            who = m[1].strip()
            if cur is None or cur.who != who or minute - cur.minute > 10:
                cur = Chunk(who, minute, header, [])
                chunks.append(cur)
            cur.minute = minute
            cur.lines.append(line)
        elif m := _HEAD_NAME.match(line):
            who = m[1].strip()
            if cur is None or cur.who != who:
                cur = Chunk(who, cur.minute if cur else 0, header, [])
                chunks.append(cur)
            cur.lines.append(line)
        elif cur is not None:
            cur.lines.append(line)
        elif line.strip():
            return _split_blocks(raw, ref) if ref is not None else [raw]
    if len(chunks) < 2:
        return [raw]
    return [(c.header + "\n" if c.header else "") + "\n".join(c.lines).strip() for c in chunks]


# ── 처리 종류 ────────────────────────────────────────────────────────────────────────────

RE_CANCEL = re.compile(r"취소|안 ?가져와도|안 ?보내도|필요 ?없|빼 ?(줘|주세요|주셔)")
RE_CHANGE = re.compile(r"말고|바꿔|변경|(으로|로) ?(해|바꿔) ?(줘|주세요|주셔)")
RE_INQUIRY = re.compile(
    r"안 ?왔|아직|왔네|만 ?왔|했잖|오는 ?거|라던데|덜 ?왔|모자라|빠졌|맞지\?|맞아\?"
)
RE_OTHER = re.compile(r"계산서|잔액|외상|입금|결제|단가|명세서")
RE_CONSULT = re.compile(
    r"쳐도 ?되|뿌려도|줘도 ?되|섞어도|희석|몇 ?배|약 ?있어|무슨 ?약|어떤 ?약|효과 ?있|병 ?걸|증상"
    r"|노래|반점|시들|말라"
)
RE_PHOTO = re.compile(r"\((사진|이미지)[^)]*\)|\[(사진|이미지)[^\]]*\]|^사진$", re.MULTILINE)
RE_PAST = re.compile(r"저번|지난번|전에 ?(거|꺼|것)|같은 ?(거|걸|것)|그 ?약|그거|늘 ?하던|하던 ?거")
RE_MORE = re.compile(
    r"하나 ?더|더 ?(갖다|가져|보내|줘|주세요|주셔)|추가 ?(로|주문|해)|또 ?(갖다|가져|보내|줘)"
)


def _no_photo(text: str) -> str:
    return RE_PHOTO.sub("", text, count=1)


_NOT_NEEDED = re.compile(r"필요 ?없")
# 「필요 없다」 앞의 말이 주문을 가리키면 취소다. 있는 표(때 말·풀이말·군말)에 없는 말만 더한다
_THE_ORDER = re.compile(
    rf"(?:{_ORDER_WORDS}|{_DELIVER_WORDS}|발송|신청|요청|예약)\S*|\S*(?:거|것|건|걸|꺼|때)|{_ITEM_HEAD}|물건|전부|모두|다"
    r"|이제|이젠|인제|이상|그냥|당분간|아예|전혀|하나도|별로|딱히|정말|진짜|완전|어제|아까|주|달"
)


def _unneeded(ref: Reference, text: str) -> tuple[str, list[str]]:
    """(주문이 아닌 것이 「필요 없다」는 말을 가린 글, 그중 무엇인지 모르는 말). 「필요 없다」
    마디에 수량·아는 품목이 없고 다른 곳에 수량이 있을 때만 가른다(「포장 필요없습니다」)."""
    if not find_qtys(text, ref):
        return text, []
    spans: list[tuple[int, int]] = []
    unknown: list[str] = []
    for m in _NOT_NEEDED.finditer(text):
        said = _CLAUSE_END.split(text[: m.start()])[-1]
        if qtys := find_qtys(said, ref):
            said = said[qtys[-1].end :]
            if not said[:1].isspace() and (particle := _TAIL.match(said)):
                said = said[particle.end() :]
        words = re.sub(r"(?:\s|(?<![가-힣])(?:따로|안))+$", "", said).split()
        if not words or find_aliases(ref, said) or any(v.regex.search(said) for v in ref.vague):
            continue
        bare = _ON_NO_ITEM.fullmatch(words[-1])
        word = bare[1] if bare else words[-1]
        tables = (_THE_ORDER, _WHEN_WORD, _SENTENCE, _FILLER, _ASKING_WORD)
        forms = (word, words[-1])
        # 「보내실·올 필요 없어요」는 안 해도 된다는 말이다
        verb = "가" <= word[-1] <= "힣" and (ord(word[-1]) - ord("가")) % 28 == 8
        if verb or RE_PAST.search(said) or any(t.fullmatch(w) for t in tables for w in forms):
            continue
        spans.append(m.span())
        if not _NO_ITEM_WORD.fullmatch(word) and not re.fullmatch(_PAY_WORD, word):
            unknown.append(word)
    return _blank(text, spans, " "), unknown


def decide_kind(text: str, qtys: list[Qty], items: list[str]) -> tuple[Kind, str]:
    if RE_CANCEL.search(text):
        return "cancel", "「취소」 등 취소 말"
    if RE_CHANGE.search(text):
        return "change", "「말고」「바꿔」 등 변경 말"
    if RE_INQUIRY.search(text):
        return "inquiry", "이미 받은·보낸 주문을 묻는 말"
    body = _no_photo(text)
    # 목록에 없는 단위만으로는 주문이라 보지 않는다 — 「3km」 같은 글이 섞인다.
    if any(q.unit and q.listed for q in qtys) or (qtys and items):
        return "order", "품목·수량"
    if RE_OTHER.search(body):
        return "other", "계산서·단가 등 주문 밖 내용"
    if RE_CONSULT.search(body) or RE_PHOTO.search(text):
        return "other", "문의만 있음"
    if items:
        return "order", "품목"
    return "other", "주문 내용을 찾지 못함"


# ── 장부 ─────────────────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class SheetLine:
    """주문운영 쪽 엑셀 한 줄(원문 그대로, 단위 칸 없음)."""

    id: str
    date: str
    by: str
    customer: str
    item: str
    qty: Number
    price: Number | None
    shipped: bool
    note: str
    source: str = "장부"


def sheet_rows(ref: Reference, lines: Iterable[SheetLine]) -> list[Row]:
    rows = []
    for line in lines:
        cust = resolve_customer(ref, line.customer)
        rows.append(
            Row(
                id=line.id,
                received_at=line.date,
                by=line.by,
                source=line.source,
                customer_name=line.customer,
                customer_code=cust.code,
                customer_cands=list(cust.candidates),
                item_raw=line.item,
                code=resolve_item(ref, line.item).code,
                qty=line.qty,
                price=line.price,
                shipped=line.shipped,
                note=line.note,
            )
        )
    return rows


def row_customer_name(ref: Reference, row: Row) -> str:
    """저장하는 글의 거래처 — 이름만.

    원장·넘길 일 까닭·단가 일감은 보관 기한 뒤에도 남는다(#304).
    """
    c = ref.customer(row.customer_code)
    if c:
        return c.name
    return f"{row.customer_name} (거래처 미확정)" if row.customer_cands else row.customer_name


def row_customer_label(ref: Reference, row: Row) -> str:
    """화면의 거래처 — 동명이면 구분 값까지. 저장하는 글에는 `row_customer_name`."""
    c = ref.customer(row.customer_code)
    return short_customer_label(ref, c) if c else row_customer_name(ref, row)


def row_item_label(ref: Reference, row: Row) -> str:
    p = ref.product(row.code)
    return f"{p.name} {p.spec}" if p else row.item_raw


def row_summary(ref: Reference, row: Row, *, with_time: bool = False, stored: bool = False) -> str:
    """장부 줄 한 줄. `stored` 는 저장하는 글(거래처는 이름만)."""
    qty = f"{_n(row.qty)}{row.unit or ''}"
    st = " [취소]" if row.status == CANCELLED else " [출고]" if row.shipped else " [미출고]"
    who = (row_customer_name if stored else row_customer_label)(ref, row)
    what = row_item_label(ref, row)
    dup = " [엑셀에 겹친 줄]" if row.mismatch else ""
    when = md(row.received_at)
    if with_time and len(row.at) >= 16:
        when = f"{when} {row.at[11:16]}"
    return f"{when} {who} · {what} {qty}{st}{dup}"


def row_origin(row: Row) -> str:
    """장부 줄의 때 · 받은 길 · 넣은 사람 — 장부에 없는 칸은 빼고."""
    when = f"{md(row.at[:10])} {row.at[11:16]}".strip() if row.at else ""
    by = f"입력 {row.by}" if row.by else ""
    return " · ".join(x for x in (when or md(row.received_at), row.source, by) if x)


def _entered_by(rows: Sequence[Row]) -> str:
    names = "·".join(r.by for r in rows if r.by)
    return f"입력: {names}, " if names else ""


def _strip_honorific(s: str) -> str:
    return re.sub(r"(씨|님)$", "", s)


def customer_rows(draft: Draft, ledger: Sequence[Row]) -> list[Row]:
    code = draft.customer.code
    pool = [code] if code else draft.customer.candidates
    name_key = _strip_honorific(norm(draft.sender))

    def hit(r: Row) -> bool:
        if r.customer_code and r.customer_code in pool:
            return True
        if not r.customer_code and any(c in pool for c in r.customer_cands):
            return True
        return bool(
            not code
            and not pool
            and name_key
            and _strip_honorific(norm(r.customer_name)) == name_key
        )

    return [r for r in ledger if hit(r)]


def _newest_first(rows: Iterable[Row]) -> list[Row]:
    return sorted(rows, key=lambda r: r.received_at, reverse=True)


def refresh_links(ref: Reference, draft: Draft, ledger: Sequence[Row]) -> Draft:
    """변경·취소·확인 요청에 이을 기존 주문."""
    draft.links = []
    draft.link_note = ""
    if draft.kind not in ("change", "cancel", "inquiry"):
        draft.selected_links = []
        return draft
    rows = [r for r in customer_rows(draft, ledger) if r.status != CANCELLED]
    if draft.kind != "inquiry":
        rows = [r for r in rows if not r.shipped]
    manual = draft.kind != "inquiry" and any(r.anon for r in rows)
    rows = [r for r in rows if not r.anon]
    picked = rows
    if draft.mentioned_codes:
        mentioned = [r for r in rows if r.code in draft.mentioned_codes]
        if mentioned:
            picked = mentioned
        elif rows:
            draft.link_note = "말한 품목과 맞는 주문이 없어 이 거래처 주문을 모두 보임"
    picked = _newest_first(picked)
    draft.links = [Link(r.id, row_summary(ref, r, with_time=True), r.code, r.by) for r in picked]
    if not draft.links:
        draft.link_note = (
            "이 거래처의 장부 주문이 없음"
            if draft.kind == "inquiry"
            else "연결할 미출고 주문이 없음"
        )
    if manual:
        draft.link_note = LINK_MANUAL
    groups: dict[str, list[Row]] = {}
    for r in picked:
        if r.code:
            groups.setdefault(r.code, []).append(r)
    draft.dup_warn = [
        f"{row_item_label(ref, g[0])} 장부에 {len(g)}줄({_entered_by(g)}"
        f"합계 {_n(sum(_num(r.qty) for r in g))}) — 같은 주문이 두 번 들어갔는지 확인"
        for g in groups.values()
        if len(g) > 1
    ]
    keep = [i for i in draft.selected_links if any(link.id == i for link in draft.links)]
    if keep:
        draft.selected_links = keep
    else:
        draft.selected_links = _preselect(ref, draft, picked)
    return draft


def _preselect(ref: Reference, draft: Draft, picked: Sequence[Row]) -> list[str]:
    """이을 주문을 미리 고른다 — 하나뿐이거나, 「A에서 B로」의 A 수량과 맞는 줄이 하나뿐일 때."""
    if len(picked) == 1:
        return [picked[0].id]
    from_raw = draft.lines[0].from_qty if draft.kind == "change" and draft.lines else ""
    if not from_raw:
        return []
    wanted = [q.value for q in find_qtys(from_raw, ref)]
    same = [r.id for r in picked if wanted and _num(r.qty) == wanted[0]]
    return same if len(same) == 1 else []


def past_orders(ref: Reference, draft: Draft, ledger: Sequence[Row]) -> list[PastOrder]:
    seen: set[str] = set()
    out = []
    for r in _newest_first(
        x for x in customer_rows(draft, ledger) if x.status != CANCELLED and x.code
    ):
        if r.code is None or r.code in seen:
            continue
        seen.add(r.code)
        out.append(PastOrder(r.id, r.code, r.qty, r.unit, r.received_at, row_summary(ref, r)))
        if len(out) == 3:
            break
    return out


# ── 같은 주문이 장부에 이미 있나 ──────────────────────────────────────────────────────────


def _day_diff(a: str, b: str) -> int:
    return abs((date.fromisoformat(a) - date.fromisoformat(b)).days)


def qty_keys(ref: Reference, qty: object, unit: str | None, code: str | None) -> list[str]:
    """비교용 수량 열쇠: 단가표 단위 수량은 숫자만, 묶음 품목은 낱개로 적힌 것도 묶음으로."""
    p, pk, n = ref.product(code), ref.pack(code), _num(qty)
    if not p or not n > 0:
        return []
    out = []
    if not unit or _same_unit(unit, p.unit):
        out.append(str(_n(n)))
    if pk and (not unit or _same_unit(unit, pk.piece)) and n % pk.per == 0:
        out.append(str(_n(n / pk.per)))
    if unit and not _same_unit(unit, p.unit) and not (pk and _same_unit(unit, pk.piece)):
        out.append(f"{_n(n)}{unit}")
    return out


@dataclass(frozen=True)
class DupRow:
    id: str
    summary: str
    origin: str


@dataclass(frozen=True)
class Duplicate:
    line: int
    rows: list[DupRow]


def find_duplicates(ref: Reference, draft: Draft, ledger: Sequence[Row] | None) -> list[Duplicate]:
    """확인을 막는 중복 — 정해진 품목의 줄만 본다."""
    codes = [[line.code] if line.code else [] for line in draft.lines]
    return _duplicates(ref, draft, ledger, codes)


def suspect_duplicates(
    ref: Reference, draft: Draft, ledger: Sequence[Row], hints: Mapping[int, Sequence[str]]
) -> list[Duplicate]:
    """미리 알리기 — 품목이 안 정해진 줄은 후보(해석 후보와 `hints` 의 줄별 AI 후보)로도 비교한다.
    확인은 막지 않는다."""
    codes = [
        [line.code] if line.code else [*line.item_cands, *hints.get(i, ())]
        for i, line in enumerate(draft.lines)
    ]
    return _duplicates(ref, draft, ledger, codes)


def _duplicates(
    ref: Reference, draft: Draft, ledger: Sequence[Row] | None, codes: Sequence[Sequence[str]]
) -> list[Duplicate]:
    """줄마다 `codes` 의 품목으로, 같은 거래처의 하루 안팎 같은 수량 장부 줄."""
    code = draft.customer.code
    if draft.kind != "order" or not code or not ledger or draft.more:
        return []
    out = []
    for i, (line, wanted) in enumerate(zip(draft.lines, codes, strict=True)):
        qty = ordered_qty(draft, line)
        keys = {c: found for c in wanted if (found := qty_keys(ref, qty, line.unit, c))}
        if not keys:
            continue
        rows = [
            r
            for r in ledger
            if r.status != CANCELLED
            and r.code in keys
            and (r.customer_code == code or (not r.customer_code and code in r.customer_cands))
            and r.received_at
            and _day_diff(r.received_at, draft.date) <= 1
            and any(k in keys[r.code] for k in qty_keys(ref, r.qty, r.unit, r.code))
        ]
        if rows:
            out.append(
                Duplicate(i, [DupRow(r.id, row_summary(ref, r), row_origin(r)) for r in rows])
            )
    return out


# ── 단위 ─────────────────────────────────────────────────────────────────────────────────


def _same_unit(a: str, b: str) -> bool:
    return a.casefold() == b.casefold()


def unit_key(customer: str, code: str | None, unit_raw: str | None) -> str:
    return f"{customer}|{code}|{unit_raw}"


def _adds_half(unit: str) -> bool:
    """「반」은 배수가 아니라 더하기다 — 기억하면 「10포 반」이 틀린다(#329)."""
    return "반" in unit


def _remembered(line: Line, draft: Draft | None) -> UnitMemo | None:
    if draft is None or not draft.unit_memory or not draft.customer.code:
        return None
    if line.unit_raw and _adds_half(line.unit_raw):  # 전에 저장된 기억도 쓰지 않는다
        return None
    return draft.unit_memory.get(unit_key(draft.customer.code, line.code, line.unit_raw))


def unit_issue(ref: Reference, line: Line, code: str | None) -> str:
    p = ref.product(code)
    if not p or not line.unit or _same_unit(line.unit, p.unit):
        return ""
    return f"단가표 {p.unit}"


def apply_unit(ref: Reference, line: Line, draft: Draft | None = None) -> Line:
    p = ref.product(line.code)
    line.conversion = ""
    line.unit_flag = ""
    if not p or line.qty_raw is None:
        return line
    q, u = line.qty_raw, line.unit_raw
    memo = _remembered(line, draft) if u and not _same_unit(u, p.unit) else None
    if memo:
        line.qty, line.unit = _n(q * memo.ratio), memo.unit
        line.conversion = f"{_n(q)}{u} → {line.qty}{memo.unit} (이전에 정함)"
        return line
    if not u:
        line.qty, line.unit = q, p.unit
        line.unit_flag = f"단위 없음 — 단가표 단위({p.unit})로 채움"
    elif _same_unit(u, p.unit):
        line.qty, line.unit = q, p.unit
    elif p.pack and _same_unit(u, p.pack.piece):
        per = p.pack.per
        if q % per == 0:
            line.qty, line.unit = _n(q / per), p.unit
            line.conversion = f"{_n(q)}{u} → {line.qty}{p.unit} ({per}{u} 단위)"
        else:
            line.qty, line.unit = None, p.unit
            line.conversion = f"{_n(q)}{u}는 {per}{u} 단위로 나눠지지 않음"
    else:
        line.qty, line.unit = q, u
        line.unit_flag = f"단가표 단위는 {p.unit} — 환산 확인"
    return line


_NOT_ITEM = re.compile(
    r"\S+님|\S+씨|(?:오늘|내일|모레|글피|이번\s?주|다음\s?주|[월화수목금토일]요일)(?:까지|중|안에|전에)?|"
    r"\d{1,2}월|\d{1,2}일(?:까지|전에|안에|중)?|\d{1,2}시(?:까지|전에|안에|중)?|"
    r"까지|전에|안에|(?:오전|오후|아침|저녁|점심)에?|하고|그리고|랑|이랑|및|좀|꼭|주소는"
)


def _item_words(text: str) -> str:
    """품목을 못 찾은 조각에서 마지막 거래처·시간·이음 말 뒤의 낱말만 남긴다 —
    「김철수 사장님 내일 오전에 복합비료」→「복합비료」(#259). 남는 게 없으면 그대로."""
    words = text.split()
    cut = max((i + 1 for i, w in enumerate(words) if _NOT_ITEM.fullmatch(w)), default=0)
    return " ".join(words[cut:]) or text


def _lead(head: str) -> int:
    """첫 수량 앞 글에서 거래처·시간·이음 말이 끝나는 자리 — 줄 원문(밑줄 근거)은 그 뒤부터다
    (#267). 그 뒤에 품목 낱말이 남지 않으면 0(원문 그대로)."""
    words = list(re.finditer(r"\S+", head))
    cut = max((i + 1 for i, w in enumerate(words) if _NOT_ITEM.fullmatch(w[0])), default=0)
    return words[cut].start() if 0 < cut < len(words) else 0


def make_line(ref: Reference, raw: str, item_text: str, q: Qty | None, line_text: str = "") -> Line:
    item = resolve_item(ref, item_text)
    line = Line(
        raw=raw.strip(),
        line_text=line_text,
        item=item_text.strip(),
        code=item.code,
        item_cands=item.cands,
        item_reason=item.reason,
        qty_raw=q.value if q else None,
        unit_raw=q.unit if q else None,
        qty=q.value if q else None,
        unit=q.unit if q else None,
    )
    if not q:
        line.qty_reason = "수량이 없음"
    return apply_unit(ref, line)


# 줄 나누기. 수를 먼저 통째로 집어 그 안의 쉼표·점(「1,000」「0.5」)은 나눔표가 되지 않는다(#293).
_PIECES = re.compile(rf"({_NUMBER})|[\n;·,.]|그리고|(?<!\S)하고(?!\S)")


# 앞 수량 뒤에 온 부탁 말(「10해주세요 비료」)은 다음 품목 이름이 아니다(#314).
_ASKED = re.compile(
    r"^\s*(?:(?:(?:해|보내)\s?)?(?:주세요|주셔요|줘요?|드려요)|부탁(?:해요|드려요|드립니다|합니다)?)"
    r"(?![가-힣])"
)


def _other_item(ref: Reference, text: str, used: list[Line]) -> bool:
    """`text` 가 `used` 줄들이 아직 말하지 않은 품목을 부르는가."""
    text = RE_CONSULT.sub("", text)  # 「무슨 약」은 주문 품목이 아니라 상담이다
    seen = {c for line in used for c in (line.code, *line.item_cands)}
    codes = find_aliases(ref, text)
    if codes:
        return not seen.issuperset(codes)
    return any(v.regex.search(text) and not seen.issuperset(v.candidates) for v in ref.vague)


# 부서 이름 — 품목이 아니고, 곳이다(#428)
_DEPT = r"(?:총무|영업|경리|관리|인사|구매|생산|개발|기획|회계)[부과]"
# 품목 말 — 조각에 남은 것이 이름씨 1~3개와 달라는 말뿐일 때만 모르는 품목이다(#335).
# 아래 낱말이나 풀이말이 섞이면 아니다. 헛막힘을 만나면 `_NO_ITEM_WORD` 에 더한다.
# 넓은 한 글자 꼬리는 넣지 않는다.
_NO_ITEM_WORD = re.compile(
    "|".join(
        (
            # 곳
            r"\S*(?:층|동|점|팀|센터|창고|공장|매장|회관|하우스|학교|회사|병원|사무소|사무실|회의실|휴게실)",
            r"\S*(?:탕비실|경비실|관리실|전산실|행정실|교무실|원장실|사장실|주차장|농장|농협|조합|마트|슈퍼)",
            r"\S*(?:식당|카페|빌딩|아파트|건물|입구|현장|로비|데스크|읍|본관|별관|신관|광역시|특별시|청)",
            r"\S*(?:농원|상회|상사|유통|물산|산업|철물|목장|원예|화원|영농|작목반|마당|삼거리|사거리)",
            r"앞|옆|뒤|안|밖|문|후문|정문|대문|밭|논|집|위|아래|밑|곳|쪽|군데|옥상|호|층|개소|동네|마을|지하|지상",
            r"서울|부산|대구|인천|광주|대전|울산|세종|경기|강원|충북|충남|전북|전남|경북|경남|제주",
            # 사람
            r"\S*(?:님|과장|대리|부장|차장|팀장|사장|실장|소장|원장|이사|주임|사원|기사|담당|담당자)",
            r"\S*(?:어르신|어머니|아버지|이장|반장|댁|아저씨|아주머니|할머니|할아버지)",
            _DEPT,
            # 때(달라는 때는 `_WHEN_WORD`)
            r"어제|지난|매주|매월|매달|매일|당일|전|후|때|날|작년|올해|지난번|저번|시|분|\S*오면",
            # 횟수·기간
            r"두|세|네|다섯|여섯|일곱|여덟|아홉|열|둘|셋|넷|한두|두세|몇|번|번째|째|차례|회",
            r"화|수|목|금|토",  # 「18일(금)」의 요일
            r"주|월|일|년|개월|달|간격|격주|마다|동안",
            # 돈·주문·전달
            r"입금|결제|계산서|세금계산서|명세서|거래명세서|거래명세표|영수증|견적|견적서|현금|카드|카톡",
            r"법인카드|외상|단가|가격|금액|원|배송|배달|택배|주문|발주|변경|취소|확인|부탁|감사",
            r"수고|요청|전화|연락|문자|번호|주문번호|주소|사진|비고|메모|수령|방문|직접|도착|출고|납품",
            r"발행|착불|선불|무료|별도|가능|불가|첨부|포함|부가세|퀵|긴급|개인|법인|반품|문의|재고|규격",
            r"포장|서비스|발송|필요|상담|당|개당|포당|단위|받는|받으실|받으시는|하차|상차|입력",
            r"출고|미출고|완료|보류|대기|미결|아니면|아니라|또는|혹은|나눠|나누어|합쳐|묶어|무료배송",
            # 제형 — 품목 이름의 뒷말
            r"액제|액상|유제|수화제|입제|분제|과립",
            # 군말
            r"네|넵|예|아|어|음|그|이|저|응|모두|전부|각각|각|총|합계|정도|쯤|씩|개|건|것|거|안녕|항상|늘",
            r"좋은|하루|한번|한|짜리|가량|남짓|이상|이하|내외|만|잘|다시|바로|미리|따로|같은|똑같이",
            r"(?i:ok|thx)|\S{2,}히|싸게|\S+하게",
        )
    )
)
# 품목 말에 함께 올 수 있는 달라는 말과 꾸밈말. 꾸밈말은 「파란 지우개」가 조용히 빠지지 않게 둔다
_ASKING_WORD = re.compile(
    r"(?:좀|도|요|추가|추가로|같이|함께|하나|더|또|및|그리고|꼭|있으면|되면|가능하면)(?:이?요)?"
)
_MODIFIER = re.compile(
    r"\S+(?:색|용|사이즈|크기)|대형|중형|소형|신형|구형|검정|검은|빨강|빨간|파랑|파란|노랑|노란|흰|하얀"
    r"|초록|큰|작은|새|국산|수입|대|중|소|특대"
)
# 달라는 때 — 「지우개 내일까지」의 지우개가 조용히 빠지지 않게 품목 말에 함께 올 수 있다
_WHEN_WORD = re.compile(
    r"(?:오늘|내일|모레|글피|이번|다음|담주|다음주|이번주|주말|주중|오전|오후|아침|저녁|점심|새벽"
    r"|낮|밤|월말|월초|급|빨리|먼저|나중|\S*요일|이따|곧|내년|일찍|중|아무때(?:나|든지|든|라도)?)"
    r"(?:중|으로|까지|안에|도|요|이요)*"
)
# 풀이말 — 문장이지 품목 나열이 아니다
_SENTENCE = re.compile(
    r"\S*(?:어요|아요|여요|해요|돼요|줘요|까요|가요|세요|셔요|네요|데요|군요|든요|래요|게요|구요|에요|예요)"
    r"|\S*(?:려요|워요|니다|니까|죠|는데|은데|인데|지만|으면|려면|면서|해서|어서|아서|워서|셔서|라서)"
    r"|\S*[눠춰쳐겨여]서|\S*(?:이면|하면|되면)"
    r"|\S*(?:었음|았음|있음|없음|해야|던|할게|할께|줄래|주라|주셔|드림|올림|배상|주고|놓고|두고)"
    r"|\S*(?:맡기고|들러|말고|가서|와서|주면|었다|았다|였다|겠다|한다|된다|있다|없다|했다|됐다)"
    r"|[못안][가-힣]+[와봐]요|\S*(?:오나요|있나요|되나요|하나요|없나요|었나요|았나요|셨나요|시나요|겠나요)|\S*언제|얼마|어디|어떻게|왜"
    r"|줘|됨|보낸|받은|받을|드릴|말한|말씀하신|하신|주신|보내신|있는|없는|하는|되는|오는|가는"
    r"|해|돼|봐|와|오|놔|다|안|못|\S+[시으]기|\S*(?:온|간|한|된|인|겠)대요?"
)
# 조사가 붙은 낱말은 늘어놓은 품목이 아니라 곳·때·화제다. 「난로」가 있어 「로」는 낱말을 정해 뗀다
_ADVERBIAL = re.compile(
    r"\S{2,}(?:으로|에|에서|에게|한테|께|은|는|처럼|마다|대로)|(?:걸|쪽|번|편|앞|층|호|택배|퀵|현금|비닐|박스)로|차질|없이"
)
# 품목 아닌 낱말에 붙는 조사(「밭으로」「전에」)
_ON_NO_ITEM = re.compile(r"(.+?)(?:으로|로|에는|에|은|는|이|가|도|만|의|을|를|과|와|요|입니다|분)")
_PARTICLE = re.compile(r"(?<=..)(?:까지|부터|이랑|랑|하고|을|를|도)$|(?<=.)이요$|(?<=..)요$")
# 「주세요」 앞의 풀이말 — 물건을 건네는 말과, 물건이 아니어도 되는 다른 일
_BRING = (
    "넣어|챙겨|보내|갖다|갔다|가져다|실어|담아|덮어|내려|놓아|놔|올려|맡겨|배달해|배송해|주문해|추가해"
    "|포장해"
)
_DO = "해|끊어|뽑아|적어|써|붙여|묶어|돌려|바꿔|확인해|알려|연락|전화|도와"
# 부탁 말부터 뒤는 품목이 아니다
_ORDERING = re.compile(
    rf"(?:(?:{_BRING}|{_DO})\s?)?"
    r"(?:주[세셰새][요여용]|주셔요|주시고|주시면|주실래요|주십시오|줘요?(?![가-힣])|드려요)"
    r"|(?:부탁|필요|주문|추가)(?:드립니다|드려요|드릴게요|해요|합니다|할게요|요)"
    r"|(?:부탁|보내|필요해)(?![가-힣])"
)
_MISTYPED = re.compile(r"주(?:[셰새][요여용]|세[여용])")
# 「새걸로」「긴거로」「통화한 대로」 — 품목 이름이 아닌 꼴. 곁의 낱말은 품목일 수 있다(#428)
_ASIDE = re.compile(
    r"(?<![가-힣])(?:(?P<head>[가-힣]+?)(?:걸|거)로|[가-힣]*[한은는운]\s?놈으?로|(?:[가-힣]*[한은던]\s?)대로)"
    r"(?![가-힣])"
)
# 「걸로」 앞의 꾸밈말 꼴 — 「새」, ㄴ 받침 한 글자(「큰」「긴」), 「…은/한/운/른/는/던」
_NIEUN = "".join(map(chr, range(ord("간"), ord("힣"), 28)))
_ADNOMINAL = re.compile(rf"새|[{_NIEUN}]|[가-힣]+[은한운른는던]")


def _aside(m: re.Match[str]) -> str:
    """덧말이면 지운다. 「호미큰걸로」처럼 꾸밈말이 아닌 것 앞에 붙은 글자는 품목일 수 있다."""
    head = m["head"]
    tables = (_ADNOMINAL, _MODIFIER, _NO_ITEM_WORD, _WHEN_WORD)
    return " " if head is None or any(t.fullmatch(head) for t in tables) else m[0]


def _stuck(head: str) -> str:
    """「호미작은걸로」처럼 꾸밈말을 붙여 쓴 이름. 덧말로 지워지니 알려야 한다. 없으면 ""."""
    if not _ADNOMINAL.fullmatch(head) or _MODIFIER.fullmatch(head):
        return ""
    tables = (_ADNOMINAL, _MODIFIER, _NO_ITEM_WORD, _WHEN_WORD, _ASKING_WORD)
    for i in range(1, len(head)):
        if _MODIFIER.fullmatch(head[i:]) and not any(t.fullmatch(head[:i]) for t in tables):
            return head[:i]
    return ""


# 날짜 말을 떼고 남는 조각(「오늘꺼」「내일점심때」「모레즈음」) — 품목이 아니다
_WHEN_LEFT = re.compile(rf"(?:{_DAY_PART})?(?:때|즈음|[꺼거껀])(?:이?요|{_TAILS})*")


_SIGNED = re.compile(r"(?:올림|드림|배상)\s*$")
_ADDRESS = re.compile(r"\d+번지|[가-힣]{2,}(?:로|길)\s?\d|[가-힣]+[시도]\s[가-힣]+[시군구]\s")
_ASKING = re.compile(r"\?|(?:되지|되나|되죠|될까|돼)(?![가-힣])")  # 상담 말과 함께면 묻는 글이다
_BETWEEN_WORDS = re.compile(r"(?:[^\w.]|_|(?<!\d)\.|\.(?!\d))+")
# 「2.5」「15일까지요」「302호로」「B101」. 「3M테이프」는 낱말이다
_NUMERIC = re.compile(
    r"\d[\d.,]*(?:\D{0,2}|[일월시분원번개년층호동]\S*)|[A-Za-z]{1,2}\d{1,4}\D{0,3}|\S*\d+[층호]\S*"
)


_NAME_TAIL = (
    r"(?:(?:씨|님)?(?:한테|에게|께|이?랑|이?네|의|이에요|예요|이요|입니다"
    r"|이|가|은|는|도|요)*(?![가-힣]))?"
)
_COUNT_SAID = re.compile(
    r"(?<![가-힣A-Za-z\d])(?:(?:한두|두세|몇|하나|둘|셋|넷|두|세|다섯|여섯|일곱|여덟|아홉|열)"
    r"(?:\s?(?:개|건))?|네\s?(?:개|건))(?:만|씩|도|요|이?랑|하고)?(?![가-힣])"
)
# 아는 품목 앞에 이음말로 붙은 토막(「장갑이랑 상토」). 뒤 낱말은 그 품목의 이름이어야 한다
_BESIDE = re.compile(
    r"(.*\S)(?:(?<=[가-힣])이랑\s|(?<=[가-힣]{2})(?:(?<!이)랑|하고요?|과|와)\s|\s?(?<![가-힣])하고요?\s|도\s?주시고\s"
    r"|\s?[/+&]\s?|\s(?:하나|둘|셋)(?:랑|하고)?\s)(\S+)(\s\S+)?"
)


def _beside(ref: Reference, text: str) -> str:
    """아는 품목 앞에 나란히 적은 모르는 품목 이름. 없으면 ""."""
    found = _BESIDE.match(text := text.strip())
    if not found or find_aliases(ref, found[1]):
        return ""
    # 「총무과 복사지, 영업과 볼펜」 — 이음말로 읽은 「과」까지가 부서 이름이다
    joined = text[: found.start(2)].split()
    if joined and _DEPT_WORD.match(joined[-1]):
        return ""
    after = found[2] + (found[3] or "" if _MODIFIER.fullmatch(found[2]) else "")
    if not find_aliases(ref, after):
        return ""
    return _unnamed(ref, found[1])


def _leftover(ref: Reference, text: str) -> tuple[list[str], bool]:
    """`text` 에 남은 품목일 수 있는 낱말과, 품목 말이 아닌 낱말이 섞였는가."""
    text = _TIME_SAID.sub(" ", _drop_dates(_mask_address(ref, text, whole=True)))
    mixed = bool(_SIGNED.search(text) or _ADDRESS.search(text))
    mixed = mixed or bool(RE_CONSULT.search(text) and _ASKING.search(text))
    if asked := _ORDERING.search(text):
        # 오타로 적은 부탁 말(「보내주셰요 장갑」) 뒤의 말은 버리지 않는다(#428)
        rest = text[asked.end() :] if _MISTYPED.search(asked[0]) else ""
        text = f"{text[: asked.start()]} {rest}"
    text = _ASIDE.sub(_aside, RE_CONSULT.sub(" ", _CONTACT_SAID.sub(" ", text)))
    # 거래처 이름과 센 수는 빼고 남은 낱말로 가른다 — 「호미 둘」의 호미는 품목이다
    names = {n for c in ref.customers for n in (c.name, c.base, c.contact) if len(n) > 1}
    for name in sorted(names, key=len, reverse=True):
        text = re.sub(re.escape(name) + _NAME_TAIL, " ", text)
    text = _COUNT_SAID.sub(" ", text)
    known = {a.word for a in ref.aliases}
    for code in find_aliases(ref, text):  # 잡힌 품목의 이름·규격에 든 낱말은 그 품목이다
        if product := ref.product(code):
            known |= {norm(w) for w in f"{product.name} {product.spec}".split() if len(w) > 1}
    units = {*_WRITTEN, *_UNITS.split("|"), *ref.units}
    found = []
    for word in _BETWEEN_WORDS.split(text):
        if not re.search(r"[가-힣A-Za-z]", word) or _NUMERIC.fullmatch(word) or word in units:
            continue
        stem = _PARTICLE.sub("", word)
        said = norm(word)
        if any(said.startswith(a) and _TAIL.fullmatch(said[len(a) :]) for a in known):
            continue
        if find_aliases(ref, word) or any(v.regex.search(word) for v in ref.vague):
            continue  # 별칭·흐린 말은 `_other_item` 이 줄로 만든다
        if any(_ASKING_WORD.fullmatch(w) for w in (word, stem)) or _MODIFIER.fullmatch(word):
            continue
        if any(_WHEN_WORD.fullmatch(w) for w in (word, stem)) or _WHEN_LEFT.fullmatch(word):
            continue
        bare = _ON_NO_ITEM.fullmatch(word)
        if (
            _SENTENCE.fullmatch(word)
            or _SENTENCE.fullmatch(stem)
            or _ADVERBIAL.fullmatch(word)
            or _ADVERBIAL.fullmatch(stem)
            or _NO_ITEM_WORD.fullmatch(word)
            or _NO_ITEM_WORD.fullmatch(stem)
            or (bare and _NO_ITEM_WORD.fullmatch(bare[1]))
            or _NO_ITEM_WORD.fullmatch(word.rstrip("0123456789"))  # 「지하1」「본관3」
        ):
            mixed = True
        else:
            found.append(stem)
    return found, mixed


def _starts_item(ref: Reference, text: str) -> bool:
    """수량 바로 뒤가 그 수량의 품목 이름인가(「10포 원예용 상토」). 「10포랑 고토」는 아니다."""
    words = _ASKED.sub("", re.sub(r"^(?:씩|만|요|정도|쯤)+", "", text)).split()
    while words and not _names_item(ref, " ".join(words)) and _MODIFIER.fullmatch(words[0]):
        words.pop(0)
    return _names_item(ref, " ".join(words))


# 칸에 담긴 말에 붙는 조사·말끝과 부탁·인사 — 이것뿐인 토막은 잃을 것이 없다
_FILLER = re.compile(
    rf"(?>{_ORDERING.pattern}|(?:감사|부탁드리)(?:하)?겠습니다|{'|'.join(_SMALL_TALK)}|"
    r"아니면|또는|이나|나|이랑|랑|하고|까지|날|자로|으로|로|씩|만|요|이요|은|는|이|가|을|를|도|과|와|에|의|정도|쯤|짜리|더|추가|또|및|"
    r"그리고|[^0-9A-Za-z가-힣])*+"
)


# 날짜 말을 빼면 이것만 남는 줄은 배송일 칸에 다 담겼다(「12/20 배송」)
_DATE_ONLY = re.compile(r"(?:까지|날|자로|쯤|에|요|이요|배송|[^0-9A-Za-z가-힣])*")


def _spans_of(ref: Reference, text: str, names: Sequence[str], phones: set[str]) -> list[slice]:
    """`text` 에서 거래처·품목·수량·때·곳 칸에 담긴 자리."""
    places = _place_spans(ref, text)
    taken = [
        slice(q.index, q.end)
        for q in find_qtys(text, ref)
        if not any(lo <= q.index < hi for lo, hi in places)
    ]
    named = []
    for word in sorted({a.word for a in ref.aliases if a.word}, key=len, reverse=True):
        spaced = r"\s*".join(map(re.escape, word))
        named += [m.span() for m in re.finditer(spaced, text, re.IGNORECASE)]
    named += [m.span() for v in ref.vague for m in v.regex.finditer(text)]
    # 품목 말에 붙은 글자는 그 낱말이다(「석회고토」「복합비료」). 띄어 적은 꾸밈말은 남는다
    for lo, hi in named:
        before = re.search(r"[^\W\d_]*\Z", text[:lo])
        after = re.match(r"[^\W\d_]*", text[hi:])
        taken.append(slice(before.start() if before else lo, hi + (after.end() if after else 0)))
    for name in filter(None, names):
        taken += [slice(*m.span()) for m in re.finditer(re.escape(name), text)]
    # 거래처 장부에 있는 번호만 서명이다. 그 밖의 번호는 받는 사람 것일 수 있다(#374)
    taken += [
        slice(*m.span()) for m in _CONTACT.finditer(text) if m["phone"] and _phones(m[0]) <= phones
    ]
    taken += [slice(start, end) for _, start, end in _note_hits(text)]
    return taken


def _unplaced(
    ref: Reference,
    text: str,
    names: Sequence[str],
    phones: set[str],
    lines: Sequence[Line],
    when: tuple[str, str],
) -> str:
    """품목 줄에서 어느 칸에도 못 들어간 글. 빈 품목 줄의 이름은 그 줄에 담긴 것이다."""
    masked = _unmark(text)
    taken = _spans_of(ref, masked, names, phones) + _date_spans(masked, *when)
    # 고른 품목의 이름·규격 낱말과, 빈 품목 줄에 담긴 낱말
    words: set[str] = set()
    for line in lines:
        if product := ref.product(line.code):
            words.update(product.name.split(), product.spec.split())
        else:
            words.update(line.item.split())
    for word in words:
        spaced = rf"(?<![^\s,.]){re.escape(word)}(?![^\s,.\d])"
        taken += [slice(*m.span()) for m in re.finditer(spaced, masked)]
    gone = bytearray(len(masked))
    for part in taken:
        gone[part] = b"\1" * len(gone[part])
    kept = []
    for m in re.finditer(
        r"[^\0]+", "".join("\0" if g else c for c, g in zip(masked, gone, strict=True))
    ):
        chunk = m[0]
        # 앞 칸에 붙은 조사(「상토는」의 「는」)는 그 낱말의 것이다
        head = re.match(r"\S*", chunk)
        if m.start() and head and _FILLER.fullmatch(head[0]):
            chunk = chunk[head.end() :]
        chunk = chunk.strip(" \t,./;·~!?^()[]{}:-")
        if chunk and not _FILLER.fullmatch(chunk):
            kept.append(" ".join(chunk.split()))
    return " ".join(kept)


def _unnamed(ref: Reference, text: str) -> str:
    """수량 없이 남은 모르는 품목 이름. 넷 이상이면 나열이 아니라 말이다."""
    words, mixed = _leftover(ref, text)
    return " ".join(words) if not mixed and len(words) <= 3 else ""


# 되풀이 말과 함께면 횟수·곳에 더해 시각·요일도 적힌 수가 한 번 치라는 뜻이다(#345)
# 곳(층·호)은 나눔표로 이어진 토막마다 한 곳이다(#350). 나눔표는 글자·숫자가 아닌 것 전부와 이음말,
# 숫자 뒤의 띄어쓰기. 토막은 숫자(앞에 글자가 붙은 것 포함)나 「지하」.
_SEGMENT = r"(?:지하[^\S\n]?\d+|(?:[A-Za-z]+-?|[^\W\d_ㆍᆞ]*)\d+|지하)"  # ㆍ 는 낱말 글자다
_JOINERS = r"(?:(?:[^\w\s#]|[ㆍᆞ])+|이?랑|이?나|하고|및|과|와|또는|또|그리고)"
_BETWEEN = rf"(?:\s*{_JOINERS}\s*|(?<=\d)\s+)"
# 층·호는 토막 뒤에서 확인한다 — 조건으로 두면 긴 숫자 나열을 자리마다 다시 훑는다
_PLACES = re.compile(rf"({_SEGMENT}(?:{_BETWEEN}{_SEGMENT})*)(\s?[층호])?")
_WORD_BEFORE = re.compile(r"([^\W_]+)[^\S\n]*\Z")
# 두 층·호 사이에 낱말이 있고 문장 끝·부탁 말이 없으면 늘어놓은 두 곳이다(#352)
_WORD = re.compile(r"[^\W\d_]{2}|[A-Za-z]")
_STOP = re.compile(
    r"[.!?]|(?:요|다|죠|까|줘)(?![가-힣])|(?<![가-힣])(?:부탁|보내|주세|배송|배달|감사)"
)
# 그 자체가 곳인 낱말 — 이름이 아니다(「본관, 3층 302호」)
_A_PLACE = re.compile(rf"(?:[A-Za-z]*\d+|지하)[층호]{_TAIL.pattern}")
# 수 뒤에 같은 줄로 이어진 곳 번호
_NEXT_PLACE = re.compile(rf"{_BETWEEN}(?:[A-Za-z]+-?)?(\d+)(?:{_BETWEEN}{_SEGMENT})*\s?[층호]")


def _without_quantities(
    ref: Reference, text: str, qtys: list[Qty], *, unknown: bool = False
) -> str:
    """품목 뒤에 단위 없이 적은 수량은 곳 토막이 아니다(#352). 같은 줄에서 같은 자릿수나 이웃한
    수의 곳 번호로 이어지면 곳이다(「301, 302호」「9, 10층」「10,301, 302호」)."""
    done = 0
    for q in qtys:
        head = max(done, text.rfind("\n", 0, q.index) + 1)
        done = q.end
        before = text[head : q.index]
        named = find_aliases(ref, before) or (unknown and _leftover(ref, before)[0])
        if q.unit is not None or not named:
            continue
        number = text[q.index : q.end]
        tails = re.findall(r",(\d{3})", number)
        eol = text.find("\n", q.end)  # 쉼표 든 수의 끝 토막은 다음 줄의 호와도 이어 본다
        if found := _NEXT_PLACE.match(text, q.end, len(text) if tails or eol < 0 else eol):
            b = found[1]
            if tails:  # 둥근 끝 토막(「10,500, 501호」)은 이웃한 번호일 때만 곳이다
                place = tails[-1][0] != "0" and abs(int(tails[-1]) - int(b)) == 1
            else:
                a = re.sub(r"\D", "", number)
                place = bool(a) and (len(a) == len(b) or abs(int(a) - int(b)) == 1)
            if place:
                continue
        text = text[: q.index] + "#" * (q.end - q.index) + text[q.end :]
    return text


def _place_spans(ref: Reference, text: str) -> list[tuple[int, int]]:
    """층·호 번호의 자리 — 그 안의 수는 수량이 아니다(「301ㆍ302호」의 301). 층·호에 다른 글자가
    이어지면 낱말이다(「10 호치키스」). 모르는 품목 뒤의 수(「지우개 10 302호」)는 남긴다."""
    if not _PLACES.search(text):
        return []
    seen = _without_quantities(ref, text, find_qtys(text, ref), unknown=True)
    return [
        m.span()
        for m in _PLACES.finditer(seen)
        if m[2] and re.match(rf"{_TAIL.pattern}(?![가-힣])", seen[m.end() :])
    ]


def _has_unit(ref: Reference, q: Qty, rest: str) -> bool:
    """「1,250자루」「1,250kg」「1,250포 반」 — 해석기가 아는 단위를 적었다(#364). 단위 칸에 든
    뒤 낱말(「10,301 그리고」)은 아니고, 영문은 곳 이름(「M동」)일 수 있어 뒤 말까지 본다."""
    if q.unit is None:
        return False
    unit = _HALF.sub("", q.unit)
    latin = unit.casefold() in _LATIN and _follows(ref, rest)
    return q.listed or unit in _WRITTEN or latin


def _joined(ref: Reference, text: str) -> bool:
    """「10,301」 — 수량 10 과 301호를 쉼표로 붙여 적은 것일 수 있다. 뒤따르는 글의 꼴은 끝이
    없어 수만 본다(#360): 단위 없는 쉼표 수는 끝 토막이 둥글어야(000·050·500) 수량이다."""
    for q in find_qtys(text, ref):
        tails = re.findall(r",(\d{3})", text[q.index : q.end])
        unround = tails and tails[-1][0] != "0" and not tails[-1].endswith("00")
        if unround and not _has_unit(ref, q, text[q.end :]):
            return True
    return False


_PLACE_MARK = re.compile(r"\s?[층호]")  # 바로 뒤에 오면 그 수는 수량이 아니라 곳이다
# ── 곳 ──────────────────────────────────────────────────────────────────────────────────
# 곳은 층·호, 곳 낱말, 그리고 나눔표로 늘어놓은 이름이다(#357). 여기 한 곳에서 끝까지 모은다.

# 층 수 없이 혼자 쓴 「지하」. 「지하철」「지하수」는 아니다
_BASEMENT = re.compile(r"(?<![가-힣])지하(?!\s?\d)(?=$|[^가-힣]|에|로|랑|이랑|하고|[과와도])")
# 곳 낱말. 갈래가 같은 둘이 붙어 있으면(「본관 별관」「본사 부산공장」) 두 곳이다
_PLACE_WORD = re.compile(
    r"(?P<wing>[본별신구]관)|(?P<dong>(?:[A-Za-z]|[가-마]|\d+)동)"
    r"|(?P<room>(?:제?\d+)?[가-힣]*(?:회의|휴게|사무|탕비|교무|행정|관리|경비|당직|상담|전산|자료|비품|원장|사장|"
    r"보건|숙직|기계|준비)실|[가-힣]*(?:창고|매장|식당)|로비|라운지|강당|현관|옥상|(?!스팀)[가-힣]+팀)"
    rf"|(?P<dept>[가-힣]*{_DEPT})"
    r"|(?P<site>(?:제?\d+)?[가-힣]*(?:지점|공장|지사)|본사|"
    r"(?!(?:장|단|문제|시|요|관|초|거|만|반|이|원|정|약|채|감|득|평|중|기|허|맹)점)[가-힣]+점)"
)
# 혼자서는 어느 곳인지 모르는 말 — 앞 낱말까지가 이름이다(「서울 지점」)
_BARE_PLACE = re.compile(r"지점|지사|공장|창고|매장|식당|사무실|팀")
_PLACE_TOKEN = re.compile(
    r"(?:[A-Za-z]|\d+)동(?![가-힣])|제?\d+(?:공장|창고|매장|지점|식당)|[A-Za-z가-힣]+"
)
_JOINED_TAIL = re.compile(
    r"(?<=..)(?:이랑|랑|하고|이나)$|(?<=[관동실점팀장사비고당부])(?:과|와|나)$"
)
_PLACE_TAIL = re.compile(
    r"(?<=..)(?:으로|에서|에는|에도|까지|이요|입니다|이에요|이며|이고)$|(?<=..)(?:로|에|의|은|는|도|요|이|을|를)$"
)
# 두 낱말 사이 — 붙어 있음(띄어쓰기·괄호·자리말)과 늘어놓음(나눔표·이음말)
_NEXT_TO = re.compile(r"(?:\s|[(\[]|앞|옆|뒤|안|쪽|으로|에서|에는|에도|로|에|의)*")
_LIST_MARK = r"[,·ㆍ・/&、，~∼～〜+:;|-]|\.(?!\s)|이?랑|이?나|하고|및|과|와|또는|또|그리고"
_LISTED = re.compile(rf"(?:\s|[()\[\]]|{_LIST_MARK}|으로|에서|에|로|도|요)*")
_HAS_MARK = re.compile(_LIST_MARK)
_RANGE = re.compile(r"\s*(?:[~∼～〜]|부터|에서)\s*")
# 늘어놓은 낱말이 거기서 끝난다 — 「문 앞에」의 「문」은 아니다
_LIST_END = re.compile(r"\s*(?:$|\n|[^\w\s]|보내|배송|배달|부탁|갖다|가져|내려|놓|두)")
# 길 이름·지번의 번호는 곳이 아니다(「중앙로 12, 3층」「진안리 12-3, 2층」)
_STREET_NO = re.compile(
    r"(?<![가-힣])(?:[가-힣\d]*[가-힣](?:(?<!으)로|길)\s?(?:\d+번길\s?)?(?P<no>\d+(?:-\d+)?)"
    r"|(?:[가-힣]+[리동가]|산)\s?\d+-\d+|\d+(?:-\d+)?번지)(?![-\d]|\s?[층호])"
)
# 층 뒤에 늘어놓아도 곳이 아니라 받는 사람인 말(「3층 사무실, 김과장」)
_PERSON = re.compile(r"(?:과장|대리|주임|계장|차장|부장|팀장|실장|사장|원장|선생|님|씨)$")
# 부서 뒤에 사람이나 「입니다」가 오면 받는 곳이 아니라 그 사람의 소속이다(「영업부 김대리」)
_AFFILIATION = re.compile(
    r"\s*(?:[가-힣#]{0,5}\s?(?:과장|대리|주임|계장|차장|부장|팀장|실장|사원|담당|님)"
    r"|[가-힣#]{0,8}(?:입니다|이에요|인데))"
)
# 부서 바로 뒤의 곳(「총무부 창고」「영업부 앞 창고」)은 그 부서의 곳 하나
_DEPT_WORD = re.compile(rf"[가-힣]*{_DEPT}")
# 곳 앞에 적은 부서·팀(「영업팀 창고」)은 그 곳과 하나다
_UNIT_LEAD = re.compile(rf"[가-힣]*{_DEPT}|(?!스팀)[가-힣]+팀")
# 못 받을 때 맡길 곳(「부재시 경비실」)은 둘째 곳이 아니다(#428)
_FALLBACK = re.compile(
    r"(?:부재(?:\s?(?:시|중))?(?:에는|에|엔|이면|면|일\s?(?:때|경우)(?:에는|엔|는)?)?"
    r"|(?:(?:(?:아무도|사람이?)\s?|(?<=[,.]\s)|(?<=[,.]))없|안\s?계시|[못안]\s?받)"
    r"(?:으면|면|을\s?(?:때|시|경우)(?:에는|엔|는)?))"
    r"[\s,:→]*\Z"
)
# 맡길 곳을 둘 적으면(「관리실이나 경비실」) 둘 다 맡길 곳이다
_OR = re.compile(r"\s?(?:이나|나|또는|아니면)\s?")
# 「복사지 A4」의 A4 는 종이 크기다
_PAPER = re.compile(r"(?<![A-Za-z])(?:A[3-5]|B[45])(?![-\d]|\s?[층호동]|\s?[,·~/]\s?[A-Z]?\d)")
# 물건을 맡기거나 전화하는 곳은 받는 곳이 아니다(「부재 시 경비실에 맡겨 주세요」)
_LEFT_AT = re.compile(r"(?:에|에다)?\s?(?:맡|전화|연락)")
# 「1,000 호미」의 000, 「10 호스」의 10 은 호수가 아니다. 띄어 쓴 「호…」 낱말은 물건이다
_NOT_HO = re.compile(
    r"(?<![\d,])\d{1,3}(?:,\d{3})*,000(?!\d)"
    r"|\d+(?=[^\S\n]+호(?!로|에|랑|이랑|와|과|도|요|입|이|는|은|을|를|까지|실|하고|부터|만)[가-힣])"
)


@dataclass
class _Atom:
    start: int
    end: int
    kind: str  # "f" 층·호, "x" 이름, 그 밖은 곳 낱말의 갈래
    name: str
    unit: str = ""


def _blank(text: str, spans: Sequence[tuple[int, int]], fill: str = "#") -> str:
    for lo, hi in spans:
        text = text[:lo] + fill * (hi - lo) + text[hi:]
    return text


def _counted_qtys(ref: Reference, text: str) -> list[Qty]:
    """아는 단위를 적은 수량. 곳 번호(「302호」)와 단위 칸에 든 뒤 낱말(「301 그리고」)은 뺀다."""
    return [
        q
        for q in find_qtys(text, ref)
        if _has_unit(ref, q, text[q.end :]) and not _PLACE_MARK.match(text, q.end)
    ]


def _placeless(ref: Reference, text: str) -> str:
    """곳이 아닌 것(전화·길 번호·날짜·수량·품목·거래처)을 같은 길이로 가린 글."""
    counted = [(q.index, q.end) for q in _counted_qtys(ref, text)]
    text = _mask_item_numbers(ref, PHONE.sub(lambda m: "#" * len(m[0]), text))
    for pattern in (_PLACE_LABEL, _PAPER, _NOT_HO):
        text = pattern.sub(lambda m: "#" * len(m[0]), text)

    def street(m: re.Match[str]) -> str:
        if m["no"]:  # 「회의실로 301, 302호」의 301 은 호수다
            more = re.match(r"\s*[,·~/]\s*(\d+)\s?호", m.string[m.end() :])
            if more and len(more[1]) == len(m["no"]):
                return m[0]
        return "#" * len(m[0])

    text = _STREET_NO.sub(street, text)
    text = _blank(text, [(m.start(), _date_end(text, m)) for m, _ in _said_dates(text)])
    text = _without_quantities(ref, text, find_qtys(text, ref), unknown=True)
    text = _blank(text, counted)
    names = {n for c in ref.customers for n in (c.name, c.base, c.contact) if len(n) > 1}
    for name in sorted(names, key=len, reverse=True):
        text = text.replace(name, "#" * len(name))
    named = [r"\s*".join(map(re.escape, a.word)) for a in ref.aliases if a.word]
    spans = [m.span() for w in named for m in re.finditer(w, text, re.IGNORECASE)]
    spans += [m.span() for v in ref.vague for m in v.regex.finditer(text)]
    return _blank(text, spans)


def _after_qty(text: str, at: int, word: str) -> bool:
    """가린 수량에 붙은 조사(「10포는 2층」의 「는」) — 곳 이름이 아니다."""
    return text[:at].endswith("#") and bool(_TAIL.fullmatch(word))


def _floors(text: str) -> list[_Atom]:
    """층·호마다 하나. 「301~303호」는 셋이고 「101-1201호」(동·호)는 하나다."""
    out = [_Atom(*m.span(), "f", "지하", "층") for m in _BASEMENT.finditer(text)]
    for m in _PLACES.finditer(text):
        if not m[2]:
            continue
        unit, at = m[2][-1], m.start()
        before = _WORD_BEFORE.search(text, max(0, at - 30), at)
        lead = before[1] if before else ""
        bare = _JOINED_TAIL.sub("", lead)  # 「로비랑 4층」의 로비는 앞 곳이다
        joiner = re.fullmatch(_JOINERS, lead) or _PLACE_WORD.fullmatch(bare)
        if joiner or not re.fullmatch(r"[^\W\d_]+", lead):
            lead = ""
        parts = list(re.finditer(_SEGMENT, m[1]))
        atoms: list[_Atom] = []
        for i, part in enumerate(parts):
            word = "".join(part[0].split()).upper()
            start, end = at + part.start(), at + part.end()
            joint = m[1][parts[i - 1].end() : part.start()] if i else ""
            last = atoms[-1] if atoms else None
            if last and word.isdecimal() and last.name.isdecimal():
                a, b = int(last.name), int(word)
                if _RANGE.fullmatch(joint) and 0 < b - a <= 30:
                    atoms += [_Atom(start, end, "f", str(n), unit) for n in range(a + 1, b)]
                elif joint == "-" and a >= 100 and b >= 100 and not 0 < b - a <= 20:
                    last.name, last.end = f"{a}-{b}", end
                    continue
            atoms.append(_Atom(start, end, "f", word, unit))
        if atoms:
            atoms[-1].end = m.end()
            # 「10포씩 301호」의 「씩」은 가려진 수량의 남은 말이다
            if (
                before
                and lead not in ("", "씩")
                and not _SPEECH.fullmatch(lead)
                and not _STOP.search(lead)
                and not _after_qty(text, before.start(), lead)
            ):
                atoms[0].name = f"{lead} {atoms[0].name}"
        out += atoms
    return sorted(out, key=lambda a: a.start)


def _name_like(ref: Reference, word: str) -> bool:
    units = "|".join(map(re.escape, {*_WRITTEN, *_LATIN, *_UNITS.split("|"), *ref.units}))
    times = "|".join(w for w in _NOT_COUNT if w not in ("층", "호"))
    amount = re.compile(rf"(?i)\d+\s?(?:{units}|{times})?{_TAIL.pattern}")  # 곳 이름이 아닌 앞 낱말
    other = amount.fullmatch(word) or _SPEECH.fullmatch(word) or _STOP.search(word)
    return not (other or _A_PLACE.fullmatch(word) or find_aliases(ref, word))


def _surely_name(ref: Reference, word: str) -> bool:
    """층·호에 붙지 않은 이름 — 곳·사람·때·돈·인사 말이 아닌 것만."""
    others = (_NO_ITEM_WORD, _NOT_ITEM, _WHEN_WORD, _ASKING_WORD, _SENTENCE, _ONLY_SMALL_TALK)
    return len(word) > 1 and _name_like(ref, word) and not any(p.fullmatch(word) for p in others)


def _gap(text: str, a: _Atom, b: _Atom) -> str:
    between = text[a.end : b.start]
    if _NEXT_TO.fullmatch(between):
        return "next"
    return "list" if _LISTED.fullmatch(between) and _HAS_MARK.search(between) else "far"


def _atoms(ref: Reference, text: str) -> list[_Atom]:
    """곳이 될 수 있는 토막: 층·호, 곳 낱말, 그리고 그것과 늘어놓은 이름."""
    floors = _floors(text)
    rest = _blank(text, [(a.start, a.end) for a in floors])
    words: list[_Atom] = []
    for m in _PLACE_TOKEN.finditer(rest):
        word = m[0]
        if _ONLY_SMALL_TALK.fullmatch(word) or _SENTENCE.fullmatch(word) or word == "지하":
            continue
        if not _PLACE_WORD.fullmatch(word):
            for tail in (_JOINED_TAIL, _PLACE_TAIL):
                word = tail.sub("", word)
        found = _PLACE_WORD.fullmatch(word)
        kind = (found.lastgroup or "x") if found else "x"
        start, end = m.start(), m.start() + len(word)
        if kind == "dept" and (
            _AFFILIATION.match(text, m.end())
            or _PAY_LABEL.search(text, max(0, start - 12), start)  # 「계산서는 경리부로」
        ):
            continue
        if _BARE_PLACE.fullmatch(word) and words and words[-1].kind == "x":
            lead = words[-1]
            if (
                text[lead.end : start].isspace()
                and not re.fullmatch(_JOINERS, lead.name)  # 「그리고 창고」는 창고다
                and not _after_qty(text, lead.start, lead.name)
                and _name_like(ref, lead.name)
            ):
                start, word = words.pop().start, f"{lead.name} {word}"
        if kind != "x" and words and not _DEPT_WORD.fullmatch(word):
            lead, gap = words[-1], text[words[-1].end : start]
            # 팀 둘은 두 곳이다
            team = _UNIT_LEAD.fullmatch(lead.name) and not _UNIT_LEAD.fullmatch(word)
            if team and gap.isspace() and "\n" not in gap:
                words.pop()
                start, word = lead.start, f"{lead.name} {word}"
        words.append(_Atom(start, end, kind, word))
    atoms = sorted(
        [*floors, *(w for w in words if w.kind != "x" and not _LEFT_AT.match(text, w.end))],
        key=lambda a: a.start,
    )
    names: dict[int, _Atom] = {}
    for first, second in itertools.pairwise(words):
        if _gap(text, first, second) != "list":
            continue
        pair = (first, second)
        floored = any(f.start >= second.end and _gap(text, second, f) == "next" for f in floors)
        headed = any(f.end <= first.start and _gap(text, f, first) == "next" for f in floors)
        if floored:  # 「본관, 별관 3층」「김과장, 본관 3층」
            if all(w.kind != "x" or _name_like(ref, w.name) for w in pair):
                names.update({w.start: w for w in pair if w.kind == "x"})
        elif (
            (headed or any(w.kind != "x" for w in pair))
            and _LIST_END.match(text, second.end)
            and all(w.kind != "x" or _surely_name(ref, w.name) for w in pair)
            and not (headed and any(_PERSON.search(w.name) for w in pair))
        ):
            names.update({w.start: w for w in pair if w.kind == "x"})
    return sorted([*atoms, *names.values()], key=lambda a: a.start)


def _named(group: Sequence[_Atom]) -> set[str]:
    return {a.name for a in group if a.kind != "f"}


def _floored(group: Sequence[_Atom]) -> set[tuple[str, str]]:
    return {(a.unit, a.name) for a in group if a.kind == "f"}


def _within(floors: set[tuple[str, str]], seen: set[tuple[str, str]]) -> bool:
    """앞에 적은 층·호를 다시 부른 것인가 — 「행복상사 3층」 뒤의 「3층」은 같은 곳이다."""
    return all(
        any(u == v and (a == b or a.endswith(f" {b}") or b.endswith(f" {a}")) for v, b in seen)
        for u, a in floors
    )


def _groups(said: str, text: str, atoms: Sequence[_Atom]) -> list[list[_Atom]]:
    """토막을 곳으로 묶는다. 붙어 있으면 한 곳이고, 같은 갈래가 또 오면 다음 곳이다.
    못 받을 때 맡길 곳(「부재시 경비실」) 하나는 뺀다 — `said` 는 가리기 전의 글이다."""
    groups: list[list[_Atom]] = []
    for atom in atoms:
        last = groups[-1] if groups else []
        same = any(a.kind == atom.kind and a.unit == atom.unit for a in last if a.kind != "x")
        # 맡길 곳은 제 글 줄에서 끝난다 — 다음 줄의 곳은 받는 곳이다
        spilled = bool(last) and "\n" in text[last[-1].end : atom.start]
        spilled = spilled and bool(
            _FALLBACK.search(said, max(0, last[0].start - 25), last[0].start)
        )
        if last and not (same or spilled) and _gap(text, last[-1], atom) == "next":
            last.append(atom)
        else:
            groups.append([atom])
    merged: list[list[_Atom]] = []
    left: int | None = None  # 방금 뺀 맡길 곳의 끝
    for group in groups:
        at = group[0].start
        if _FALLBACK.search(said, max(0, at - 25), at) or (
            left is not None and _OR.fullmatch(said, left, at)
        ):
            left = group[-1].end
            continue
        left = None
        head = merged[-1] if merged else []
        if head and _gap(text, head[-1], group[0]) == "list":
            units = {u for u, _ in _floored(head)}, {u for u, _ in _floored(group)}
            # 「본관, 3층 302호」「3층, 휴게실」「3층, 302호」는 한 곳이다
            lone = (not _floored(head) and not _named(group)) or (
                not _named(head) and not _floored(group)
            )
            split = not (_named(head) and _named(group)) and all(units) and not units[0] & units[1]
            if lone or split:
                head += group
                continue
        merged.append(group)
    return merged


def _own_quantities(groups: Sequence[Sequence[_Atom]], at: Sequence[int]) -> bool:
    """곳마다 제 수량이 있다(「2층 10포, 3층 5포」) — 수량 하나를 나눠 갖지 않는다."""
    between = all(
        any(a[-1].end <= q < b[0].start for q in at) for a, b in itertools.pairwise(groups)
    )
    return between and any(q < groups[0][0].start or q >= groups[-1][-1].end for q in at)


def _listed_on(said: str, groups: Sequence[Sequence[_Atom]]) -> bool:
    """「창고도」「회의실에도」「그리고 창고」「10포씩」 — 곳을 늘어놓은 말이다. `said` 는 가리기
    전의 글이다."""
    return "씩" in said or any(
        re.match(r"(?:에|에다|에다가|으로|로|쪽|쪽에)?도(?![가-힣])", said[g[-1].end :])
        or re.search(r"(?:그리고|및)\s*$", said[: g[0].start])
        for g in groups
    )


def _without_lone_team(text: str, found: list[list[_Atom]], single: set[str]) -> list[list[_Atom]]:
    """품목 너머의 팀 하나(「영업팀 복사지 3박스 3층 회의실」)는 부서처럼 소속이다. 곳과 늘어놓으면
    (「영업팀, 창고」) 곳이다."""

    def lone(i: int) -> bool:
        group = found[i]
        if not all(a.name in single and a.name.endswith("팀") for a in group):
            return False
        near = [(found[j][-1], group[0]) for j in (i - 1,) if j >= 0]
        near += [(group[-1], found[j][0]) for j in (i + 1,) if j < len(found)]
        return all(_gap(text, a, b) == "far" for a, b in near)

    return [g for i, g in enumerate(found) if not lone(i)] or found


def places(ref: Reference, text: str) -> list[str]:
    """수량을 나눠 가질 수 있는 곳 — 둘 이상이면 곳마다인지 합친 수인지 알 수 없다."""
    masked = _placeless(ref, text)
    qtys = sorted(q.index for q in find_qtys(text, ref))
    found: list[list[_Atom]] = []
    # 앞에 적은 곳마다 한 번만 셈한다 — (끝 자리, 이름, 층·호, 그 뒤 첫 문장 끝이 끝나는 자리)
    seen: list[tuple[int, set[str], set[tuple[str, str]], int]] = []
    groups = _groups(text, masked, _atoms(ref, masked))
    # 부서는 둘 이상일 때만 따로 곳이다 — 하나뿐이면 층·방과 한 곳(「총무부 … 3층 회의실」)
    departments = {
        a.name.split()[0]
        for group in groups
        for a in group
        if a.kind == "dept" or a.name.endswith("팀") or _DEPT_WORD.fullmatch(a.name.split()[0])
    }
    single = departments if len(departments) < 2 else set()
    if any(name.endswith("팀") for name in single) and _listed_on(text, groups):
        single = set()
    for group in groups:
        at = group[0].start
        more, floors = _named(group) - single, _floored(group)
        for end, known, floored, stop in seen:
            if not floors:
                if more <= known:
                    break
            elif _within(floors, floored) and (known <= more or more <= known):
                # 사이에 낱말만 있으면 늘어놓은 두 곳. 문장 끝이나 수량이 끼면 다시 부른 것(#352)
                q = bisect.bisect_left(qtys, end)
                said = q < len(qtys) and qtys[q] < at
                if stop <= at or said or not _WORD.search(text, end, at):
                    break
        else:
            found.append(group)
            end = group[-1].end
            stopped = _STOP.search(text, end)
            seen.append((end, more, floors, stopped.end() if stopped else len(text) + 1))
    if single:
        found = [g for g in found if any(a.kind != "dept" for a in g)] or found
        found = _without_lone_team(masked, found, single)
    if len(found) > 1 and _own_quantities(found, [q.index for q in _counted_qtys(ref, text)]):
        return []
    return [" ".join(a.name + a.unit for a in group) for group in found]


def _item_start(ref: Reference, text: str, prev: int, at: int, line: Line) -> int:
    """앞 줄의 원문이 끝나고 이 줄의 원문이 시작하는 자리 — 제 품목 말, 없으면 마지막 쉼표."""
    between = text[prev:at]
    words = [a.word for a in ref.aliases if a.word and a.code == line.code]
    named = [
        m.start()
        for word in words
        for m in re.finditer(r"\s*".join(map(re.escape, word)), between, re.IGNORECASE)
    ]
    if named:
        return prev + max(named)
    comma = between.rfind(",")
    return prev + comma + 1 if comma >= 0 else at


def _line_cuts(
    ref: Reference,
    text: str,
    row: tuple[int, int],
    here: Sequence[tuple[int, int]],
    lines: Sequence[Line],
    counted: dict[int, int],
) -> tuple[bool, list[int]]:
    """한 글 줄을 품목 줄마다 끊는 자리와, 곳을 품목 앞에 적었는지."""
    start, end = row
    before = False
    if len(here) > 1:
        head = text[start : here[0][0]]
        # 앞 문장의 곳(「3층 사무실입니다.」)은 품목 앞에 적은 곳이 아니다
        opening = max((m.end() for m in _STOP.finditer(head)), default=0)
        before = bool(places(ref, head[opening:]))
    cuts = [
        start,
        *(
            counted[j] if before and j in counted else _item_start(ref, text, prev, pos, lines[i])
            for (prev, j), (pos, i) in itertools.pairwise(here)
        ),
        end,
    ]
    return before, cuts


def _where_said(
    ref: Reference, text: str, lines: Sequence[Line], at: Sequence[int], counted: dict[int, int]
) -> str:
    """품목마다 곳이 다르게 읽히면 「상토 2층·3층 / 석회고토 4층」 — 직원이 보고 고치는 비고."""
    said: dict[int, str] = {}
    start = 0
    for row in text.split("\n"):
        end = start + len(row)
        if here := sorted((pos, i) for i, pos in enumerate(at) if start <= pos <= end):
            before, cuts = _line_cuts(ref, text, (start, end), here, lines, counted)
            tail = max(counted.get(i, p) for p, i in here)
            if not (before and places(ref, text[tail:end])):
                for (_, i), (lo, hi) in zip(here, itertools.pairwise(cuts), strict=True):
                    if found := places(ref, text[lo:hi]):
                        said[i] = "·".join(found)
        start = end + 1
    if len(set(said.values())) < 2:
        return ""
    names = {}
    for i in said:
        product = ref.product(lines[i].code)
        # 곳이 품목 이름으로 읽힌 줄(「3층 2박스」)은 무엇이 가는지 몰라 요약하지 않는다
        if not product and _PLACES.search(lines[i].item):
            return ""
        names[i] = product.name if product else lines[i].item
    wheres = {name: {said[i] for i in said if names[i] == name} for name in names.values()}
    parts = []
    for i, where in sorted(said.items()):
        name, qty = names[i], lines[i].qty_raw
        if len(wheres[name]) > 1 and qty is not None:  # 같은 품목이 두 곳이면 몇 개씩인지
            name = f"{name} {_n(qty)}{lines[i].unit_raw or ''}"
        parts.append(f"{name} {where}")
    return " / ".join(dict.fromkeys(parts))


def _add_where(where: str, note: str) -> str:
    """곳 요약을 비고 앞에 둔다(길면 뒤가 잘린다). 요약에 담긴 곳만 적은 조각은 뺀다."""
    if not where:
        return note
    words = sorted({w for part in where.split(" / ") for w in re.split("[ ·]", part)}, key=len)

    def repeats(part: str) -> bool:
        for word in reversed(words):
            part = part.replace(word, " ")
        return bool(_FILLER.fullmatch(part))

    return " / ".join([where, *(p for p in note.split(" / ") if p and not repeats(p))])


def _count_places(
    ref: Reference,
    total: int,
    text: str,
    lines: list[Line],
    at: Sequence[int],
    counted: dict[int, int],
) -> None:
    """줄마다 제 원문에 적힌 곳을 센다. 곳이 품목 줄 밖에 따로 있거나 어느 줄에도 곳이 둘이
    아니면 누구 것인지 알 수 없어 모두 `total` 곳이다. 한 글 줄에 곳이 붙은 품목과 없는 품목이
    섞이면 그 글 줄 안에서만 정하고 다른 글 줄은 건드리지 않는다.
    `counted` 는 수량을 적은 줄 → 그 수량이 끝나는 자리. 곳을 품목 앞에 적은 글 줄은 앞 수량
    뒤에서 끊고, 앞뒤에 다 적었으면 그 글 줄의 수량을 비운다."""
    own, start, apart = [1] * len(lines), 0, False
    for row in text.split("\n"):
        end = start + len(row)
        here = sorted((pos, i) for i, pos in enumerate(at) if start <= pos <= end)
        if here:
            before, cuts = _line_cuts(ref, text, (start, end), here, lines, counted)
            if before and places(ref, text[max(counted.get(i, p) for p, i in here) : end]):
                for _, i in here:
                    _unknown_owner(lines[i])
            placed, bare = 0, []
            for (_, i), (lo, hi) in zip(here, itertools.pairwise(cuts), strict=True):
                n = len(places(ref, text[lo:hi]))
                own[i] = max(n, 1)
                placed += bool(n)
                if not n and i in counted:
                    bare.append(i)
            # 곳 없는 품목: 곳을 적은 품목이 하나면 그 글 줄의 곳 수, 여럿이면 누구 것인지 모른다
            if placed == 1:
                for i in bare:
                    own[i] = max(len(places(ref, row)), 1)
            elif placed:
                for i in bare:
                    _unknown_owner(lines[i])
        else:
            apart = apart or len(places(ref, row)) > 1
        start = end + 1
    unknown = apart or max(own, default=1) < 2
    for line, count in zip(lines, own, strict=True):
        line.places = total if unknown else count


def _unknown_owner(line: Line) -> None:
    line.qty = line.qty_raw = None
    line.unit_flag = line.conversion = ""
    line.qty_reason = "곳이 어느 품목 것인지 알 수 없음"


def share_places(lines: list[Line], got: Reading) -> None:
    """저장해 둔 줄에 지금 읽은 곳 수를 옮긴다. 짝이 없는 글 줄은 모든 곳이고, 손으로 더한 줄은
    그대로다."""
    ask = next((a for a in got.asks if a.kind == "places"), None)
    read_as = {(x.raw, x.item): x for x in got.lines}
    for line in lines:
        if not line.raw:
            continue
        found = read_as.get((line.raw, line.item))
        if ask:
            line.places = found.places if found else len(ask.words)


def _repeats(ref: Reference, text: str) -> bool:
    """「10포씩 / 2층 3층」「10포 5일, 12일」 — 적힌 수가 전부인지 알 수 없다(#330·#345)."""
    masked = _mask_item_numbers(ref, PHONE.sub(lambda m: "#" * len(m[0]), text))
    if _EVERY.search(masked):
        weekday = any(re.search("요일|욜", m[0]) for m, _ in _said_dates(masked))
        return weekday or bool(_COUNTED.search(masked) or _HOUR.search(masked))
    return _joined(ref, masked)


def _many_days(text: str) -> bool:
    """날짜나 요일이 서로 다르게 둘 이상인가 — 고를 칸이 없는 변경 글의 수량은 비워 둔다."""
    said: dict[bool, set[str]] = {True: set(), False: set()}  # 요일 말인가
    for m, _ in _said_dates(PHONE.sub(lambda m: "#" * len(m[0]), text)):
        if m["wd"] or m["dd"] or m["mo"] or m["mrel"]:
            said[bool(m["wd"])].add("".join(m[0].split()))
    return any(len(words) > 1 for words in said.values())


# 위 숫자(_NOT_COUNT)를 버려도 되는 것은 주소·시각·금액·날짜로 읽힐 때뿐이다(#340)
_DROPPED = re.compile(
    rf"({_NUMBER})\s?(?:{'|'.join(_NOT_COUNT)})"
    r"|(?<![가-힣])(?:두|세|네|다섯|여섯|일곱|여덟|아홉|열)\s?(?:번(?![째호])|차례|달)"
)
_READ = re.compile(
    rf"{_NUMBER}\s?(?:(?:만|천|억)?원|번지|번길|번째|호|층|월분)|"  # 금액·주소
    r"(?<!\d)(?:(?:19|20)\d\d년|(?:1[0-2]|[1-9])월|\d{1,2}분\s?(?:전|뒤|후))"
)
# 때 말이 앞뒤에 붙은 시각. 둘 이상이면 여러 번이라는 뜻일 수 있어 읽었다고 하지 않는다
_TIME = re.compile(
    rf"(?:오전|오후|아침|저녁|점심|낮|밤|일|오늘|내일|모레|글피|#)\s?{_CLOCK}"
    rf"|(?<!\d){_CLOCK}\s?(?:에|부터|이전|이후|전|경|배송|배달|도착|출고)"
)


def _dropped(ref: Reference, text: str) -> bool:
    """수량으로 쓰지 않고 버린 숫자+셈 말이 글에 남았는가 — 있으면 적힌 수가 전부가 아닐 수 있다."""
    masked = _mask_times(PHONE.sub(lambda m: "#" * len(m[0]), text))
    masked = _mask_item_numbers(ref, masked)
    times = [m.span() for m in _TIME.finditer(masked)]
    read = [m.span() for m in _READ.finditer(masked)] + (times if len(times) < 2 else [])
    return any(
        not any(a <= m.start() < b for a, b in read)
        and (not m[1] or _after_number(ref, masked[m.end(1) :]) is None)
        for m in _DROPPED.finditer(masked)
    )


ITEM_TEXT_MAX = 500  # 주문 줄 `item_raw` 의 길이


# 홀로 선 줄에 이것이 있으면 달라는 말이다 — 글머리표, 「도·하나·추가·주세요」
_LEAD_BULLET = re.compile(r"^[^\S\n]*[-*•·][^\S\n]*")
_GIVE = r"추가|주[세셰새][요여용]|주셔요|줘"
_WANTED = re.compile(
    rf"{_LEAD_BULLET.pattern}|(?<=[가-힣]{{2}})도(?:요)?(?![가-힣])|하나(?![가-힣])"
    rf"|(?<![가-힣])하나요(?![가-힣])|{_GIVE}"
)
# 「좀·필요·부탁」은 맺음말(「답장 부탁드려요」)과 꼴이 같아 알리기만 한다
_SOFT_ASK = re.compile(r"좀(?![가-힣])|필요(?!\s?없)|부탁|주문(?:이?요)?$")
_SOFT_END = re.compile(r"(?:필요|부탁|주문)(?:이?요|해요)?[\s.!~^]*$")
# 막지 않고 알리는 말의 머리 — 확인 단추 자리에 보이고, 카드를 안 보는 확인 길은 이 건을 뺀다
MAYBE_ITEM = "품목일 수 있음: "


# 표 머리 줄(「품명 수량」)과 받는 사람을 적은 줄(「받는사람 ○○○」) — 품목이 아니다
_HEADER = re.compile(
    rf"(?:(?:no|번호|순번|{_ITEM_HEAD}|수량|단위|규격|비고)(?![가-힣A-Za-z])|[\s/|])+",
    re.IGNORECASE,
)
_RECIPIENT = re.compile(r"\s*(?:(?:받는|보내는)\s?(?:사람|분)|수령인)(?![가-힣])")


# 「배송일」「발주서」「주문내역」 — 주문·배송 말에 한두 글자가 붙은 이름표
_LABEL_WORD = re.compile(rf"(?:{_ORDER_WORDS})[가-힣]{{1,2}}|(?:{_DELIVER_WORDS})[가-힣]")
# 「배송일: 내일」「배송지: …」 — 이름표와 값을 적은 줄
_LABELLED = re.compile(r"(?P<label>[^:：]+)[:：](?P<value>.+)")
# 「배송지」「납품장소」 — 배송 말로 시작하는 이름표의 값은 품목이 아니다(「배송품」은 품목이다)
_DELIVERY_LABEL = re.compile(rf"(?:{_DELIVER_WORDS})\s?(?:(?![품목])[가-힣])*")
# 「납품장소: 본관」의 이름표는 곳이 아니다
_PLACE_LABEL = re.compile(
    rf"^[^\S\n]*(?:[-*•·][^\S\n]*)?"
    rf"(?:{_DELIVERY_LABEL.pattern}|[가-힣 ]*(?:장소|주소))(?=\s?[:：])",
    re.MULTILINE,
)


def _label_word(word: str) -> bool:
    """이름표 말 — 주문·배송 말의 꼴이거나, 품목 아닌 말 둘을 붙인 것(「방문수령」)."""
    return bool(_LABEL_WORD.fullmatch(word)) or any(
        _NO_ITEM_WORD.fullmatch(word[:i]) and _NO_ITEM_WORD.fullmatch(word[i:])
        for i in range(2, len(word) - 1)
    )


def _object(ref: Reference, word: str) -> str:
    """달라는 말 앞의 낱말이 품목 이름이면 그 이름. 그 자리에 주격 조사는 오지 않아 끝의 「이」는
    이름이다(「양동이 주세요」)."""
    if name := _unnamed(ref, word):
        return name
    tables = (_NO_ITEM_WORD, _ASKING_WORD, _WHEN_WORD, _SENTENCE, _ADVERBIAL)
    whole = len(word) > 2 and word.endswith("이") and not any(t.fullmatch(word) for t in tables)
    whole = whole and not _NUMERIC.fullmatch(word)  # 「107동이」
    return word if whole else ""


def _asked(ref: Reference, piece: str) -> str:
    """군말·곳·사람 말이 섞여도 무엇을 달라는지 보이는 토막의 품목 이름(「아 장갑도 주세요」,
    「- 양동이」). 없으면 ""."""
    bare = _LEAD_BULLET.sub("", piece).strip(" \t.!~^")
    end = re.search(r"(?<![가-힣])하나요$|(?<=[가-힣]{2})도요$", bare)
    give = _ORDERING.search(bare)
    if give and give.end() == len(bare) and re.search(_GIVE, give[0]):
        words = bare[: give.start()].split()
    elif end:
        words = bare[: end.start()].split()
        if end[0] == "도요":
            return _object(ref, words[-1]) if words else ""
    elif _LEAD_BULLET.match(piece):
        words = bare.split()
    else:
        return ""
    if len(words) == 1 and not words[0].endswith("도"):
        return _object(ref, words[0])
    # 「X도」 뒤에는 달라는 말을 꾸미는 말만 온다. 「이라도」「그래도」는 이름이 아니다
    fillers = (_NO_ITEM_WORD, _ASKING_WORD, _COUNT_SAID, _WHEN_WORD, _SENTENCE, _ADVERBIAL)
    for i, word in reversed(list(enumerate(words))):
        if (too := re.fullmatch(r"([가-힣A-Za-z]+[^라래])도", word)) and all(
            w not in ("안", "못") and any(t.fullmatch(w) for t in fillers) for w in words[i + 1 :]
        ):
            return _object(ref, too[1])
    return ""


# 「주세요」를 붙여 쓴 앞말이 「열어·불러·세워」처럼 끝나면 풀이말이다
_VERB_END = re.compile(r"[어아여워러려춰눠쳐겨펴켜져와봐놔둬줘해]$")
_DO_ASKED = re.compile(rf"(?:{_DO})\s?(?=주|줘)")
# 「밭에도」「이대로」「거기에라도」 — 곳·방법 말이지 달라는 물건이 아니다
_AIMED = re.compile(r".+(?:대로|에서|에게|한테|으로|에|께)(?:도|만|라도)?")
_SO_STILL = re.compile(r"(?:[그이저]|아무)래")  # 「그래도」「아무래도」
_EVEN = re.compile(r".+라도|..+래도")  # 「…라도」 — 「모래도」의 모래는 이름이다


def _unclear(body: str, name: str) -> bool:
    """「주세요」가 그 이름을 달라는 말인지 글의 꼴로 가를 수 없는가."""
    give = _ORDERING.search(body)
    if give and _DO_ASKED.match(give[0]):  # 「알려 주세요」「해 주세요」
        return True
    if any(f"{w}도" in body and _EVEN.fullmatch(f"{w}도") for w in name.split()):
        return True
    if not give or give[0][0] not in "주줘":
        return False
    head = body[: give.start()]
    # 「지게차 불러주세요」는 띄어 써도(「불러 주세요」) 같다. 낱말 하나(「왕겨」)는 물건으로 본다
    words = [w for w in name.split() if not _MODIFIER.fullmatch(w)]
    if re.search(r"[가-힣]$", head):
        return len(name.split()) > 1 or bool(_VERB_END.search(head))
    return len(words) > 1 and bool(_VERB_END.search(head.rstrip()))


def _lone_name(ref: Reference, row: str, piece: str) -> tuple[str, bool]:
    """수량 없이 홀로 선 글 줄의 모르는 품목 이름과, 그 이름을 달라는 것이 분명해 막는지.
    인사·서명·곳·때 말·머리·이름표 줄이면 이름이 없다."""
    nothing = "", False
    if _small_talk(row.strip(), (), set()) or _RECIPIENT.match(row):
        return nothing
    body = _LEAD_BULLET.sub("", piece)
    asks = _WANTED.search(body) or _SOFT_ASK.search(body)
    label = ""
    if not asks and (field := _LABELLED.fullmatch(body)):
        label, value = field["label"].strip(), field["value"]
        delivery = bool(_DELIVERY_LABEL.fullmatch(label))
        # 「납품내역: 장갑」의 장갑은 품목일 수 있다 — 곳을 묻는 이름표만 조용하다
        if (delivery and label.endswith(("지", "처", "곳", "장소", "주소"))) or _ADDRESS.search(
            value
        ):
            return nothing
        # 「희망일: 내일」은 날짜 칸에 담겼다. 「장갑: 내일」은 장갑일 수 있다
        dated = _said_dates(value) and not _leftover(ref, value)[0]
        if dated and (
            delivery or label.endswith(("일", "날", "때")) or all(map(_label_word, label.split()))
        ):
            return nothing
    name = _unnamed(ref, row) and _unnamed(ref, piece)
    if not name and (soft := _SOFT_END.search(body)):
        name = _unnamed(ref, body[: soft.start()])
    name = name or _asked(ref, piece)
    name = " ".join(
        w
        for w in name.split()
        if not _AIMED.fullmatch(w) and not (_SO_STILL.fullmatch(w) and f"{w}도" in body)
    )
    if not asks and all(map(_label_word, name.split())):
        return nothing
    if not name or _PLACE_WORD.fullmatch(name) or _HEADER.fullmatch(name):
        return nothing
    if label and not re.search(_ITEM_HEAD, label):  # 「X: 값」은 알리기만 한다
        return name, False
    return name, bool(_WANTED.search(row)) and not _unclear(body, name)


def _mask_customers(ref: Reference, text: str) -> str:
    """품목 말이 든 거래처 이름(「○○ 옥수수작목반」)을 가린다. 길이는 그대로."""
    names = {n for c in ref.customers for n in (c.name, c.base) if n}
    for name in sorted(names, key=len, reverse=True):
        inner = [a.word for a in ref.aliases if a.word and a.word in norm(name)]
        if any(len(word) < len(norm(name)) for word in inner):
            spaced = r"\s*".join(map(re.escape, name.replace(" ", "")))
            thing = any(norm(name).endswith(word) for word in inner)

            def hide(m: re.Match[str], thing: bool = thing) -> str:
                # 「푸른퇴비도 주세요」「푸른퇴비 10포」는 퇴비를 달라는 말이다
                if thing and _asked_for(ref, m.string[m.end() :]):
                    return m[0]
                return " " * len(m[0])

            text = re.sub(spaced, hide, text)
    return text


def _asked_for(ref: Reference, after: str) -> bool:
    after = after.split("\n")[0].lstrip()
    qtys = find_qtys(after, ref)
    counted = bool(qtys) and qtys[0].index == 0
    asked = re.match(rf"(?:도|을|를)(?![가-힣])|(?:{_GIVE})", after)
    return counted or bool(asked or _COUNT_SAID.match(after))


def build_lines(
    ref: Reference, text: str, maybe: list[str] | None = None, where: list[str] | None = None
) -> list[Line]:
    """품목 줄. `maybe` 에는 막지 않고 알리기만 할, 홀로 선 이름을, `where` 에는 품목마다 다른
    곳의 요약을 담는다."""
    lines: list[Line] = []
    at: list[int] = []  # 줄마다 그 줄이 읽힌 자리(곳 세기)
    counted: dict[int, int] = {}  # 수량을 적은 줄 → 그 수량이 끝나는 자리

    def add(line: Line, pos: int, qty_end: int | None = None) -> None:
        if qty_end is not None:
            counted[len(lines)] = qty_end
        lines.append(line)
        at.append(pos)

    # 점으로 적은 전화번호가 문장 나누기에 쪼개지지 않게 먼저 붙임표로 바꾼다.
    src = _no_photo(text)
    body = PHONE.sub(
        lambda m: m[0].replace(".", "-"), src
    )  # 같은 길이 — 줄 원문은 src 에서 되찾는다
    numbered = body
    body = _mask_customers(ref, _unmark(body))  # 번호는 조각을 나눌 뿐이다
    # 「12. 20.」의 점에서 조각이 갈리지 않게 한다 — 길이는 그대로
    body = re.sub(_DOTTED, lambda m: f"{m['pm']}/{m['pd']}".ljust(len(m[0])), body)
    unsure = _repeats(ref, body) or _dropped(ref, body)
    located = _place_spans(ref, body)
    spans, start = [], 0
    for sep in [*(m for m in _PIECES.finditer(body) if not m[1]), None]:
        end = sep.start() if sep else len(body)
        piece = body[start:end]
        if piece.strip():
            spans.append((start + len(piece) - len(piece.lstrip()), start + len(piece.rstrip())))
        start = sep.end() if sep else end
    found = [
        [
            q
            for q in find_qtys(body[lo:hi], ref)
            if not any(start <= lo + q.index < end for start, end in located)
        ]
        for lo, hi in spans
    ]
    # 수량을 적은 글 줄 — 그 줄에 남은 낱말은 품목일 수 있다
    ordered = {body.rfind("\n", 0, lo) for (lo, _), qs in zip(spans, found, strict=True) if qs}
    if ordered:  # 주문 목록의 번호 줄은 수량이 없어도 품목 줄이다(「2. 모종삽」)
        ordered |= {
            start
            for start in (body.rfind("\n", 0, lo) for lo, _ in spans)
            if body[start + 1 :].split("\n", 1)[0] != numbered[start + 1 :].split("\n", 1)[0]
        }
    for (lo, hi), qs in zip(spans, found, strict=True):
        seg = body[lo:hi]
        eol = src.find("\n", hi)
        whole = src[src.rfind("\n", 0, lo) + 1 : eol if eol >= 0 else len(src)].strip()
        if len(whole) > ITEM_TEXT_MAX:  # 앞에서 자르면 품목이 빠질 수 있어 조각만 남긴다
            whole = ""
        if not qs:
            if _other_item(ref, seg, []):
                add(make_line(ref, src[lo:hi], seg, None, whole), lo)
            elif body.rfind("\n", 0, lo) in ordered:
                if name := _unnamed(ref, seg):
                    add(make_line(ref, src[lo:hi], name, None, whole), lo)
            elif ordered:
                row = src[src.rfind("\n", 0, lo) + 1 : eol if eol >= 0 else len(src)]
                name, wanted = _lone_name(ref, row, seg)
                if not name:
                    continue
                if wanted:
                    add(make_line(ref, src[lo:hi], name, None, whole), lo)
                # 이름만 선 사람 이름 꼴은 서명·받는 사람이라 알리지 않는다
                elif maybe is not None and (
                    _SOFT_ASK.search(seg) or not re.fullmatch(rf"{_SURNAME}{_GIVEN}{{2}}", name)
                ):
                    maybe.append(name)
            continue
        raw = src[lo + _lead(seg[: qs[0].index]) : hi].strip()
        prev, first, taken = 0, len(lines), False
        for i, q in enumerate(qs):
            item_text = seg[prev : q.index]
            if i:
                item_text = _ASKED.sub("", item_text)
            elif name := _beside(ref, item_text):
                add(make_line(ref, raw, name, None, whole), lo + prev)
            if not find_aliases(ref, item_text):
                # 제 이름이 앞에 없는 끝 수량만 뒤의 이름을 갖는다(「10포 상토」).
                # 모르는 품목은 남의 이름을 빌리지 않는다(#335)
                named = any(v.regex.search(item_text) for v in ref.vague) or bool(
                    _leftover(ref, item_text)[0]
                )
                last = i == len(qs) - 1 and not named
                after = seg[q.end :]
                if last and _starts_item(ref, after):
                    item_text = after
                elif (  # 「10포 지우개」
                    last
                    and not item_text.strip()
                    and after[:1].isspace()
                    and not find_aliases(ref, after)
                    and (name := _unnamed(ref, after))
                ):
                    item_text, taken = name, True
                else:  # 흐린 말(「비료」)로 걸린 조각도 거래처·시간 말은 뺀다(#267)
                    item_text = _item_words(item_text)
            line = make_line(ref, raw, item_text, None if unsure else q, whole)
            add(line, lo + q.index, lo + q.end)
            prev = q.end
        # 마지막 수량 뒤에 남은 품목은 수량 빈 줄로 막는다(#321·#335)
        tail = seg[qs[-1].end :]
        if not tail[:1].isspace() and (particle := _TAIL.match(tail)):  # 단위에 붙은 조사·말끝
            tail = tail[particle.end() :]
        if _other_item(ref, tail, lines[first:]):
            words = _item_words(_ASKED.sub("", tail).strip())
            add(make_line(ref, raw, words, None, whole), lo + qs[-1].end)
        if not taken and (name := _unnamed(ref, tail)):
            add(make_line(ref, raw, name, None, whole), lo + qs[-1].end)
    if (total := len(places(ref, text))) > 1:
        _count_places(ref, total, body, lines, at, counted)
    if where is not None and len(lines) > 1:
        where.append(_where_said(ref, body, lines, at, counted))
    if maybe is not None:  # 「호미작은걸로」
        for said in _ASIDE.finditer(body):
            if (name := _stuck(said["head"] or "")) and not find_aliases(ref, name):
                maybe.append(name)
    return lines


def apply_memory(ref: Reference, draft: Draft) -> Draft:
    """단위가 어긋난 줄 중 사람이 전에 정한 것은 그대로 채운다."""
    for line in draft.lines:
        if (
            line.code
            and line.qty_raw is not None
            and unit_issue(ref, line, line.code)
            and _remembered(line, draft)
        ):
            apply_unit(ref, line, draft)
    return draft


# ── 초안 ─────────────────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Reading:
    lines: list[Line]
    date: str
    date_flag: str
    asks: list[Ask]
    notices: list[str]  # 막지 않고 카드에 알리는 말
    where: str  # 품목마다 곳이 다를 때의 요약 — 비고에 적는다


def read(ref: Reference, text: str, day: str) -> Reading:
    """주문 글의 줄·배송일·물음. 새 해석·종류 바꾸기·옛 초안 열기가 같이 쓴다."""
    said = _mask_item_numbers(ref, PHONE.sub(lambda m: "#" * len(m[0]), text))
    delivery, flag, asks = delivery_from(said, day)
    if len(found := places(ref, text)) > 1:
        asks.append(Ask("places", found, ["each", "total"]))
    if owners := mixed_owners(ref, text):
        asks.append(Ask("split", owners, ["one"]))
    maybe: list[str] = []
    where: list[str] = []
    lines = build_lines(ref, text, maybe, where)
    maybe += _unneeded(ref, text)[1]
    names = ", ".join(dict.fromkeys(maybe))
    notices = [f"{MAYBE_ITEM}{names}"] if names else []
    return Reading(lines, delivery, flag, asks, notices, "".join(where))


def parse(
    ref: Reference,
    text: str,
    *,
    sender: str = "",
    at: str = "",
    source: str = "카톡",
    ledger: Sequence[Row] = (),
    unit_memory: dict[str, UnitMemo] | None = None,
    today: str = "",
) -> Draft:
    """붙여넣은 글 하나 → 초안. `today` 는 글에 날짜가 없을 때의 접수일(YYYY-MM-DD)."""
    pasted = clean_paste(text)
    body_text = pasted.text
    who = (sender or pasted.sender or "").strip()
    if not at and pasted.date:
        at = f"{pasted.date} {pasted.time or '00:00'}"
    day = at[:10] or today
    no_photo = _no_photo(body_text)
    qtys = find_qtys(no_photo, ref)
    mentioned = find_aliases(ref, _mask_customers(ref, no_photo))
    kind, kind_reason = decide_kind(_unneeded(ref, body_text)[0], qtys, mentioned)
    draft = Draft(
        original=text,
        text=body_text,
        sender=who,
        at=at,
        date=day,
        kind=kind,
        kind_reason=kind_reason,
        customer=resolve_customer(ref, who),
        ref_past=bool(RE_PAST.search(body_text)),
        mentioned_codes=mentioned,
        mentioned_qtys=[q.raw for q in qtys],
        photo=bool(RE_PHOTO.search(body_text)),
        source=source if source in SOURCES else "카톡",
        more=bool(RE_MORE.search(body_text)),
        unit_memory=dict(unit_memory or {}),
    )
    if draft.customer.code is None and not draft.customer.candidates:
        draft.customer = customer_in_text(ref, body_text) or draft.customer
    if len(pasted.senders) > 1:
        draft.warnings.append(
            f"보낸 사람이 여럿({'·'.join(pasted.senders)}) — 한 사람 것만 붙이세요"
        )
    if draft.customer.warn:
        draft.warnings.append(draft.customer.warn)

    if RE_CONSULT.search(no_photo) or (draft.photo and re.search(r"약|병|벌레|잎", body_text)):
        m = RE_CONSULT.search(no_photo)
        draft.consult = Consult(True, f"「{m[0]}」 — 약·재배 문의" if m else "사진 문의")
    if draft.photo:
        draft.warnings.append("사진은 해석하지 않음 — 원본을 붙여 두고 직접 입력")

    if kind == "order":
        got = read(ref, body_text, day)
        draft.lines, draft.asks = got.lines, got.asks
        draft.warnings += got.notices
        draft.delivery_date, draft.date_flag = got.date, got.date_flag
        names = _party_names(ref, who, body_text, draft.customer.code)
        buyer = ref.customer(draft.customer.code)
        phones = _phones(buyer.phone) if buyer else set()
        when = (day, draft.delivery_date)
        note = order_note(ref, body_text, names, phones, draft.lines, when)
        draft.note = _add_where(got.where, note)
    elif kind == "change":
        q = qtys[-1] if qtys else None
        if mentioned:
            item_text = _mask_customers(ref, body_text)
        else:
            found = re.search(r"[가-힣]*비닐|[가-힣]*약|[가-힣]*비료", body_text)
            item_text = found[0] if found else ""
        unsure = _repeats(ref, no_photo) or _many_days(no_photo) or _dropped(ref, no_photo)
        unsure = unsure or len(places(ref, no_photo)) > 1
        line = make_line(ref, body_text, item_text, None if unsure else q)
        line.from_qty = qtys[0].raw if len(qtys) > 1 else ""
        draft.lines = [line]
        draft.note = _said_note(body_text)
    elif kind == "inquiry":
        draft.note = _said_note(body_text)
    if kind == "other":
        if re.search(r"계산서|잔액|외상|입금|결제|명세서", no_photo):
            draft.handoffs.append(Handoff("경리", "계산서·잔액 문의"))
        if "단가" in no_photo:
            owner = ref.owner(ref.customer(draft.customer.code))
            draft.handoffs.append(
                Handoff(
                    f"담당영업({owner})" if owner else "담당영업",
                    "단가 문의 — 접수에서 확정하지 않음",
                )
            )
    if draft.consult.needed:
        draft.handoffs.append(Handoff("상담팀", draft.consult.reason))
    if draft.ref_past:
        draft.past_orders = past_orders(ref, draft, ledger)
    refresh_links(ref, draft, ledger)
    apply_memory(ref, draft)
    return draft


def set_customer(ref: Reference, draft: Draft, code: str | None, ledger: Sequence[Row]) -> Draft:
    """거래처를 고른 뒤 다시 계산."""
    draft.customer = CustomerPick(
        code or None,
        [] if code else draft.customer.candidates,
        "" if code else draft.customer.reason,
        draft.customer.warn,
    )
    apply_memory(ref, draft)
    if draft.ref_past:
        draft.past_orders = past_orders(ref, draft, ledger)
    return refresh_links(ref, draft, ledger)


def set_kind(ref: Reference, draft: Draft, kind: Kind, ledger: Sequence[Row]) -> Draft:
    draft.kind = kind
    if kind in ("order", "change") and not draft.lines:
        draft.lines = [Line()]
    if kind == "order" and (draft.asks is None or not draft.delivery_date):
        got = read(ref, draft.text, draft.date)
        if draft.asks is None:
            draft.asks = got.asks
            draft.warnings += got.notices
            # 화면의 줄은 그대로 두므로, 줄이 없는 모르는 품목은 알린다(#431)
            have = {line.item for line in draft.lines}
            if lost := [x.item for x in got.lines if not x.code and x.item and x.item not in have]:
                draft.warnings.append(MAYBE_ITEM + ", ".join(lost))
            share_places(draft.lines, got)
            if got.where not in draft.note:
                draft.note = _add_where(got.where, draft.note)
        if not draft.delivery_date:
            draft.delivery_date, draft.date_flag = got.date, got.date_flag
    return refresh_links(ref, draft, ledger)


# ── 확인 전 검사 ─────────────────────────────────────────────────────────────────────────


QTY_LIMIT = 999_999_999  # `OrderLine.qty`(12,3)에 담기는 크기


def ordered_qty(draft: Draft, line: Line) -> Number:
    """장부에 넣고 장부와 견주는 수량. 「곳마다」의 곱하기는 여기 한 곳뿐이다."""
    return _n(round(_num(line.qty) * draft.times(line), 3))


_ASK_MSG = {
    "date": "배송일({})",
    "places": "수량({} 곳마다인지)",
    "split": "손님마다 빈 줄로 띄우세요",
}


def validate(ref: Reference, draft: Draft, ledger: Sequence[Row] | None = None) -> list[Missing]:
    """빈 칸. `ledger` 를 주면 장부 중복까지 본다(화면·확인은 늘 준다)."""
    miss: list[Missing] = []
    if draft.kind != "other" and not draft.customer.code:
        miss.append({"field": "customer", "msg": "거래처"})
    if draft.kind == "order":
        if not draft.lines:
            miss.append({"field": "lines", "msg": "품목 줄"})
        for i, line in enumerate(draft.lines):
            if not line.code:
                miss.append({"field": f"line{i}.code", "msg": f"{i + 1}줄 품목"})
            if not 0 < ordered_qty(draft, line) < QTY_LIMIT:
                miss.append({"field": f"line{i}.qty", "msg": f"{i + 1}줄 수량"})
            if not line.unit:
                miss.append({"field": f"line{i}.unit", "msg": f"{i + 1}줄 단위"})
            elif issue := unit_issue(ref, line, line.code):
                miss.append({"field": f"line{i}.unit", "msg": f"{i + 1}줄 단위({issue})"})
        asked_date = any(a.kind == "date" for a in draft.asks or ())
        if not draft.delivery_date and not asked_date:
            miss.append({"field": "deliveryDate", "msg": "배송일"})
        miss += _unanswered(draft, draft.asks or ())
        if ledger is not None:
            for dup in find_duplicates(ref, draft, ledger):
                ok = draft.lines[dup.line].dup_ok
                if any(r.id not in ok for r in dup.rows):
                    miss.append(
                        {
                            "field": f"line{dup.line}.dup",
                            "msg": f"{dup.line + 1}줄",
                        }
                    )
    if draft.kind == "cancel" and not draft.selected_links:
        miss.append({"field": "links", "msg": "취소할 기존 주문"})
    if draft.kind == "change":
        if len(draft.selected_links) != 1:
            miss.append({"field": "links", "msg": "바꿀 기존 주문 1건"})
        if len(draft.lines) > 1:  # 첫 줄만 반영하므로 나머지를 말없이 버리지 않는다
            miss.append({"field": "lines", "msg": "바꿀 품목은 1줄"})
        first = draft.lines[0] if draft.lines else None
        if first is None or not 0 < ordered_qty(draft, first) < QTY_LIMIT:
            miss.append({"field": "line0.qty", "msg": "바꿀 수량"})
        # 새 주문으로 읽은 건을 변경으로 바꿔도 곳 물음은 남는다
        miss += _unanswered(draft, [a for a in (draft.places_ask,) if a])
        link = next(
            (x for x in draft.links if draft.selected_links and x.id == draft.selected_links[0]),
            None,
        )
        code = (first.code if first else None) or (link.code if link else None)
        if first and (issue := unit_issue(ref, first, code)):
            miss.append({"field": "line0.unit", "msg": f"바꿀 단위({issue})"})
    return miss


def _unanswered(draft: Draft, asks: Sequence[Ask]) -> list[Missing]:
    return [
        {"field": f"ask.{a.kind}", "msg": _ASK_MSG[a.kind].format("·".join(a.words))}
        for a in asks
        if not (a.answer or (a.kind == "date" and draft.delivery_date))
    ]


# ── 확인: 장부·넘길 일에 반영(새 상태를 돌려준다) ────────────────────────────────────────


@dataclass(frozen=True)
class Confirmed:
    state: State
    done: list[str]
    added: list[Row]
    changed: list[Row]


def confirm(ref: Reference, draft: Draft, state: State, *, by: str = "한") -> Confirmed:
    miss = validate(ref, draft, state.ledger)
    if miss:
        raise MissingFields(miss)
    ledger = [replace(r) for r in state.ledger]
    handoffs = list(state.handoffs)
    unit_memory = dict(state.unit_memory)
    seq = state.seq
    today = draft.date
    cust = ref.customer(draft.customer.code)
    who = customer_label(ref, cust) if cust else draft.sender
    done: list[str] = []
    added: list[Row] = []
    changed: list[Row] = []
    source = draft.source or "카톡"
    stamp = f"{md(today)} {source}"

    def add_note(row: Row, s: str) -> None:
        row.note = f"{row.note} / {s}" if row.note else s

    def after_print(row: Row, what: str) -> None:
        """인쇄한 배차표에 있던 주문을 바꾸면 눈에 띄게 + 배차에 넘김."""
        if not row.printed:
            return
        row.alert = f"인쇄 후 {what}({stamp})"
        handoffs.append(
            HandoffRecord(draft.at, "배차", who, draft.text, f"{row.alert}: {said(row)}")
        )
        done.append(f"넘김: 배차 — {row.alert}")

    def remember(line: Line, code: str | None) -> None:
        """말 단위가 단가표와 달랐던 줄: 사람이 정한 단위·배수를 기억."""
        p = ref.product(code)
        if not p or not cust or not line.unit_raw or _same_unit(line.unit_raw, p.unit):
            return
        if p.pack and _same_unit(line.unit_raw, p.pack.piece):
            return
        if _adds_half(line.unit_raw):
            return
        if not _num(line.qty_raw) > 0 or line.unit != p.unit:
            return
        ratio = _n(_num(line.qty) / _num(line.qty_raw))
        unit_memory[unit_key(cust.code, code, line.unit_raw)] = UnitMemo(p.unit, ratio)

    def find(row_id: str) -> Row:
        return next(r for r in ledger if r.id == row_id)

    def said(row: Row) -> str:
        """원장 `done`·넘길 일 까닭에 남는 글."""
        return row_summary(ref, row, stored=True)

    if draft.kind == "order":
        assert cust is not None
        for line in draft.lines:
            seq += 1
            remember(line, line.code)
            row = Row(
                id=f"K{seq}",
                received_at=today,
                at=draft.at or "",
                by=by,
                source=source,
                customer_name=cust.name,
                customer_code=cust.code,
                item_raw=line.line_text or line.raw,
                code=line.code,
                qty=ordered_qty(draft, line),
                unit=line.unit or "",
                price=None if line.price is None else _n(line.price),
                delivery_date=draft.delivery_date,
                note=draft.note,
                original=draft.text,
            )
            ledger.append(row)
            added.append(row)
            done.append(f"장부 추가: {said(row)}")
    elif draft.kind == "cancel":
        for row_id in draft.selected_links:
            row = find(row_id)
            row.status = CANCELLED
            add_note(row, f"취소({stamp})")
            changed.append(row)
            done.append(f"취소: {said(row)} — 새 줄 없음")
            after_print(row, "취소")
    elif draft.kind == "change":
        row = find(draft.selected_links[0])
        line = draft.lines[0]
        before = f"{_n(row.qty)}{row.unit or ''}"
        remember(line, line.code or row.code)
        row.qty = ordered_qty(draft, line)
        if line.unit:
            row.unit = line.unit
        if line.code:
            row.code = line.code
        # 비고 칸 값(#368). 이미 적힌 말이면 되풀이하지 않는다
        # 비고의 상대 날짜는 보여 줄 때 줄을 받은 날로 풀린다. 변경 글의 날로 먼저 푼다(#371)
        note = dated(draft.note, draft.date)
        if note and f" / {note} / " not in f" / {dated(row.note, row.received_at)} / ":
            add_note(row, note)
        what = f"{before} → {row.qty}{row.unit or ''}"
        if draft.delivery_date and draft.delivery_date != row.delivery_date:
            what += f", 배송 {md(row.delivery_date) or '미정'} → {md(draft.delivery_date)}"
            row.delivery_date = draft.delivery_date
        add_note(row, f"변경({stamp}): {what}")
        changed.append(row)
        done.append(f"변경: {said(row)} — 새 줄 없음")
        after_print(row, f"변경 {what}")
    elif draft.kind == "inquiry":
        msg = f"거래처 확인 요청({stamp}): {draft.text.replace(chr(10), ' ')}"
        for row_id in draft.selected_links:
            row = find(row_id)
            row.check = f"{row.check} / {msg}" if row.check else msg
            changed.append(row)
            done.append(f"확인 요청 표시: {said(row)}")
        reason = " / ".join(draft.dup_warn) or "기존 주문 확인 요청"
        handoffs.append(HandoffRecord(draft.at, "접수 확인", who, draft.text, reason))
        if not draft.selected_links:
            done.append("넘길 일에 확인 요청 추가 (연결한 주문 없음)")
    for h in draft.handoffs:
        handoffs.append(HandoffRecord(draft.at, h.to, who, draft.text, h.reason))
        done.append(f"넘김: {h.to}")
    if draft.kind == "other" and not draft.handoffs:
        handoffs.append(HandoffRecord(draft.at, "접수 확인", who, draft.text, "주문 아님"))
        done.append("넘길 일에 추가")
    return Confirmed(State(ledger, handoffs, seq, unit_memory), done, added, changed)


# ── 배차표 ───────────────────────────────────────────────────────────────────────────────


class DispatchRow(TypedDict):
    id: str
    date: str
    driver: str
    seq: str
    customer: str
    twin: str  # 동명 구분 값
    apart: str  # 동명일 때만: 이름 뒤에 붙이는 「 · 구분 값 · 전화」
    phone: str
    item: str
    qty: str
    note: str
    alert: str
    cancelled: bool
    duplicated: bool  # 엑셀에 같은 id 두 줄


def dispatch_rows(ref: Reference, ledger: Sequence[Row], day: str) -> list[DispatchRow]:
    """배송일별, 취소 제외(인쇄 뒤 취소된 줄은 남겨 표시)."""
    out: list[DispatchRow] = []
    for r in ledger:
        if r.delivery_date != day or (r.status == CANCELLED and not r.printed):
            continue
        c = ref.customer(r.customer_code)
        out.append(
            {
                "id": r.id,
                "date": r.delivery_date,
                "driver": r.driver or "",
                "seq": r.seq or "",
                "customer": c.name if c else r.customer_name,
                "twin": ref.twin(c),
                "apart": _apart(ref, c),
                "phone": c.phone if c else "",
                "item": row_item_label(ref, r),
                "qty": f"{_n(r.qty)}{r.unit or ''}",
                "note": dated(" / ".join(x for x in (r.note, r.check) if x), r.received_at),
                "alert": r.alert or "",
                "cancelled": r.status == CANCELLED,
                "duplicated": r.mismatch,
            }
        )

    def order(row: DispatchRow) -> tuple[str, float]:
        return (row["driver"] or "힣", _num(row["seq"]) or 999)

    return sorted(out, key=order)


def mark_printed(ref: Reference, ledger: Sequence[Row], day: str) -> int:
    """인쇄: 그날 배차표에 실린 줄에 표시."""
    ids = {r["id"] for r in dispatch_rows(ref, ledger, day)}
    for r in ledger:
        if r.id in ids and r.status != CANCELLED:
            r.printed = True
    return len(ids)


def needs_price(row: Row) -> bool:
    """단가 미확인: 취소 안 된 줄 중 단가가 비었음. 거래처를 기다리는 줄은 거래처부터 정한다."""
    return row.status != CANCELLED and row.price is None and bool(row.customer_code)


# ── 자료 읽기(JSON 꼴) ───────────────────────────────────────────────────────────────────


def _customer(row: Mapping[str, Any]) -> Customer:
    pairs: list[tuple[str, object]] = [
        *(row.get("extra") or {}).items(),
        *(
            (key.removeprefix(EXTRA_PREFIX), value)
            for key, value in row.items()
            if key.startswith(EXTRA_PREFIX)
        ),
        *((name, row.get(old)) for old, name in OLD_COLUMNS.items()),
    ]
    extra: dict[str, str] = {}
    for name, value in pairs:
        if value:
            extra.setdefault(str(name), str(value))
    return Customer(
        extra=tuple(extra.items()),
        **{k: str(row.get(k) or "") for k in ("code", "name", "contact", "phone", "address")},
    )


def reference_from_dict(data: Mapping[str, Any]) -> Reference:
    """`{"customers": [...], "products": [...], "vague": [...], "roles": {...}}` → Reference.

    거래처 줄의 추가 칸은 `"extra": {이름: 값}`, `extra:<이름>` 키, 옛 키(`OLD_COLUMNS`)로 받는다.
    `roles` 는 `{"twin": 추가 칸 이름, "owner": 추가 칸 이름}` 이고 없어도 된다.
    """

    def product(p: Mapping[str, Any]) -> Product:
        pack = p.get("pack")
        return Product(
            code=str(p["code"]),
            name=str(p["name"] or ""),
            spec=str(p.get("spec") or ""),
            unit=str(p["unit"] or ""),
            price=int(p["price"]) if p.get("price") is not None else None,
            aliases=tuple(str(a) for a in p.get("aliases") or ()),
            pack=Pack(int(pack["per"]), str(pack["piece"])) if pack else None,
        )

    roles = data.get("roles") or {}
    return Reference(
        customers=tuple(_customer(c) for c in data.get("customers", [])),
        twin_key=str(roles.get("twin") or ""),
        owner_key=str(roles.get("owner") or ""),
        products=tuple(product(p) for p in data.get("products", [])),
        vague=tuple(
            Vague(str(v["pattern"]), tuple(map(str, v.get("candidates") or ())), str(v["why"]))
            for v in data.get("vague", [])
        ),
    )


# ── 초안 저장(JSON) ──────────────────────────────────────────────────────────────────────


def draft_to_dict(draft: Draft) -> dict[str, Any]:
    data = asdict(draft)
    data["unit_memory"] = {k: asdict(v) for k, v in draft.unit_memory.items()}
    return data


def _known[T](cls: type[T], data: Mapping[str, Any]) -> T:
    """모르는 칸은 버린다 — 뒤 판이 저장한 초안도 열린다."""
    names = {f.name for f in fields(cls)}  # type: ignore[arg-type]
    return cls(**{k: v for k, v in data.items() if k in names})


def draft_from_dict(data: Mapping[str, Any]) -> Draft:
    d = dict(data)
    d["customer"] = _known(CustomerPick, d["customer"])
    d["lines"] = [_known(Line, x) for x in d.get("lines", [])]
    d["past_orders"] = [_known(PastOrder, x) for x in d.get("past_orders", [])]
    d["links"] = [_known(Link, x) for x in d.get("links", [])]
    d["consult"] = _known(Consult, d.get("consult", {}))
    d["handoffs"] = [_known(Handoff, x) for x in d.get("handoffs", [])]
    d["unit_memory"] = {k: _known(UnitMemo, v) for k, v in d.get("unit_memory", {}).items()}
    if d.get("asks") is not None:
        d["asks"] = [_known(Ask, x) for x in d["asks"]]
    return _known(Draft, d)
