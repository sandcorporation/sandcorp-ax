"""주문 접수 흐름의 모델: 확인한 주문 줄, 환산 기억, 기준 자료. 모두 `TenantScoped`.

붙여넣기·건·원장·넘길 일·출력 표시는 틀(`intake.models`)에 있다. 정본은 고객사의 엑셀이다.
"""

from __future__ import annotations

from django.db import models
from sandcorp_kit.core.ids import new_ulid
from sandcorp_kit.core.models import TenantScoped


class OrderLine(TenantScoped):
    """확인한 주문의 품목 줄 하나. pk 는 서버가 만들고, `ref` 는 엑셀 주문장부 id 칸 값이다.

    `ref` 는 새 줄이면 서버가 만든 ulid, 엑셀에 있던 줄을 고친 것이면 그 줄의 id — 테넌트 안에서만
    유일하다(두 테넌트 엑셀에 같은 id 가 있어도 서로 막지 않는다).
    """

    class Status(models.TextChoices):
        ACTIVE = "정상", "정상"
        CANCELLED = "취소", "취소"

    id = models.CharField(primary_key=True, max_length=26, default=new_ulid, editable=False)
    ref = models.CharField(max_length=64)
    message = models.ForeignKey(
        "intake.Message", on_delete=models.PROTECT, related_name="order_lines"
    )
    received_on = models.DateField()
    at = models.CharField(max_length=16, blank=True)
    source = models.CharField(max_length=16)
    by = models.CharField(max_length=100, blank=True)
    customer_code = models.CharField(max_length=32)
    customer_name = models.CharField(max_length=100)
    item_raw = models.CharField(max_length=500, blank=True)
    code = models.CharField(max_length=32)
    qty = models.DecimalField(max_digits=12, decimal_places=3)
    unit = models.CharField(max_length=16)
    price = models.PositiveIntegerField(null=True, blank=True)
    delivery_on = models.DateField(null=True, blank=True)
    status = models.CharField(max_length=8, choices=Status.choices, default=Status.ACTIVE)
    note = models.CharField(max_length=500, blank=True)
    asked = models.CharField(max_length=1000, blank=True)

    class Meta:
        ordering = ("received_on", "id")
        constraints = [  # noqa: RUF012 — Django Meta
            models.UniqueConstraint(fields=["tenant", "ref"], name="orders_orderline_ref")
        ]

    def __str__(self) -> str:
        return self.ref


class UnitMemory(TenantScoped):
    """환산 기억: 거래처·품목·말 단위 → 사람이 정한 단위와 배수(확인 때 해석기가 남긴다)."""

    key = models.CharField(max_length=200)
    unit = models.CharField(max_length=16)
    ratio = models.FloatField()

    class Meta:
        constraints = [  # noqa: RUF012 — Django Meta
            models.UniqueConstraint(fields=["tenant", "key"], name="orders_unitmemory_key")
        ]

    def __str__(self) -> str:
        return self.key


# ── 기준 자료: 해석기가 쓰는 테넌트별 거래처·품목·애매한 말 ─────────────────────────────


class Customer(TenantScoped):
    code = models.CharField(max_length=32)
    name = models.CharField(max_length=100)
    kind = models.CharField(max_length=32, blank=True)
    village = models.CharField(max_length=100, blank=True)
    contact = models.CharField(max_length=100, blank=True)
    phone = models.CharField(max_length=32, blank=True)
    sales = models.CharField(max_length=100, blank=True)

    class Meta:
        ordering = ("code",)
        constraints = [  # noqa: RUF012 — Django Meta
            models.UniqueConstraint(fields=["tenant", "code"], name="orders_customer_code")
        ]

    def __str__(self) -> str:
        return f"{self.code} {self.name}"


class Product(TenantScoped):
    code = models.CharField(max_length=32)
    name = models.CharField(max_length=200)
    spec = models.CharField(max_length=100, blank=True)
    unit = models.CharField(max_length=16)
    price = models.PositiveIntegerField(null=True, blank=True)
    aliases = models.JSONField(default=list, blank=True)
    pack_per = models.PositiveIntegerField(null=True, blank=True)
    pack_piece = models.CharField(max_length=16, blank=True)

    class Meta:
        ordering = ("code",)
        constraints = [  # noqa: RUF012 — Django Meta
            models.UniqueConstraint(fields=["tenant", "code"], name="orders_product_code")
        ]

    def __str__(self) -> str:
        return f"{self.code} {self.name}"


class VagueWord(TenantScoped):
    """하나로 정할 수 없는 말(정규식)과 그 까닭."""

    position = models.PositiveIntegerField(default=0)
    pattern = models.CharField(max_length=200)
    candidates = models.JSONField(default=list, blank=True)
    why = models.CharField(max_length=200)

    class Meta:
        ordering = ("position", "id")

    def __str__(self) -> str:
        return self.pattern
