"""고객사 공용 모형: 종류(`customers`·`products`·`orders`)마다 칸과 필수 여부. 코드로 고정한다.

종류 키는 사본 키(`Snapshot.sheet`)이고 칸 이름은 사본 줄 `values` 의 키다. 줄의 id(거래처·품목
코드, 주문 줄 id)는 칸이 아니라 `SheetBinding.id_col` 이 정한다.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ModelField:
    name: str
    label: str
    required: bool = False


KINDS: dict[str, str] = {"customers": "거래처", "products": "품목", "orders": "주문"}

FIELDS: dict[str, tuple[ModelField, ...]] = {
    "customers": (
        ModelField("name", "이름", required=True),
        ModelField("phone", "전화"),
        ModelField("address", "주소"),
        ModelField("contact", "담당자"),
        ModelField("kind", "구분"),
        ModelField("village", "마을"),
        ModelField("sales", "영업 담당"),
    ),
    "products": (
        ModelField("name", "이름", required=True),
        ModelField("unit", "단위", required=True),
        ModelField("spec", "규격"),
        ModelField("price", "단가"),
        ModelField("aliases", "다른 이름"),
    ),
    "orders": (
        ModelField("received_at", "받은 날", required=True),
        ModelField("customer_code", "거래처 코드", required=True),
        ModelField("code", "품목 코드", required=True),
        ModelField("qty", "수량", required=True),
        ModelField("unit", "단위"),
        ModelField("price", "단가"),
        ModelField("delivery_date", "배송일"),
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
