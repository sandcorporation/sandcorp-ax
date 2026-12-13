"""고객사 공용 모형: 종류(`customers`·`products`·`orders`)마다 칸과 필수 여부. 코드로 고정한다.

종류 키는 사본 키(`Snapshot.sheet`)이고 칸 이름은 사본 줄 `values` 의 키다. 줄의 id(거래처·품목
코드, 주문 줄 id)는 칸이 아니라 `SheetBinding.id_col` 이 정한다. 거래처에는 여기 적은 칸 말고
고객사가 이름 붙인 추가 칸(`extra:<이름>`)이 더 있을 수 있다.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ModelField:
    name: str
    label: str
    required: bool = False
    type: str = ""  # 파일 값을 맞추는 꼴: "number"·"date"·"soft_date"(글도 둔다), 빈 글이면 글


KINDS: dict[str, str] = {"customers": "거래처", "products": "품목", "orders": "주문"}

EXTRA_PREFIX = "extra:"
"""거래처의 칸 이름 중 고객사가 정한 추가 칸을 가리키는 앞머리."""
EXTRA_NAME_LIMIT = 58
"""추가 칸 이름의 길이 한도 — `ColumnMap.model_field` 64자에서 앞머리를 뺀 길이."""
OLD_COLUMNS = {"kind": "구분", "village": "마을", "sales": "담당영업"}
"""모형에서 뺀 옛 거래처 칸 → 그 값을 받는 추가 칸 이름."""

FIELDS: dict[str, tuple[ModelField, ...]] = {
    "customers": (
        ModelField("name", "이름", required=True),
        ModelField("phone", "전화"),
        ModelField("address", "주소"),
        ModelField("contact", "담당자"),
    ),
    "products": (
        ModelField("name", "이름", required=True),
        ModelField("unit", "단위", required=True),
        ModelField("spec", "규격"),
        ModelField("price", "단가", type="number"),
        ModelField("aliases", "다른 이름"),
    ),
    "orders": (
        ModelField("received_at", "받은 날", required=True, type="date"),
        ModelField("customer_code", "거래처 코드", required=True),
        ModelField("code", "품목 코드", required=True),
        ModelField("qty", "수량", required=True, type="number"),
        ModelField("unit", "단위"),
        ModelField("price", "단가", type="number"),
        ModelField("delivery_date", "배송일", type="soft_date"),
        ModelField("customer_name", "거래처 이름"),
        ModelField("item_raw", "받은 품목 글"),
        ModelField("at", "받은 때"),
        ModelField("by", "받은 사람"),
        ModelField("source", "받은 길"),
        ModelField("status", "상태"),
        ModelField("check", "확인할 것"),
        ModelField("note", "비고"),
        ModelField("seq", "회차"),
        ModelField("driver", "기사"),
        ModelField("shipped", "출고"),
    ),
}
