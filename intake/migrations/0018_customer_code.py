"""건·넘길 일에 거래처 코드 칸을 더하고 있던 줄을 채운다. 되돌리면 칸을 지운다.

건: 주문 흐름 초안의 거래처 코드, 없으면(보관 기한이 초안을 비운 건) 그 건 주문 줄의 코드가 하나로
모일 때 그 코드. 넘길 일: 건 코드, 없으면 이름이 그 테넌트 거래처 하나와 정확히 같을 때 그 코드 —
보류 넘길 일은 초안의 보낸 사람, 그 밖은 표시 줄의 「 · 」 앞이 이름이다.
"""

from collections import defaultdict
from collections.abc import Callable
from typing import Any

from django.conf import settings
from django.db import migrations, models
from django.db.models import QuerySet

HELD = "보류"
BATCH = 1000


def _only(codes: set[str]) -> str:
    return next(iter(codes)) if len(codes) == 1 else ""


def _picked(draft: Any) -> str:
    picked = draft.get("customer") if isinstance(draft, dict) else None
    return str(picked.get("code") or "")[:32] if isinstance(picked, dict) else ""


def _fill(manager: Any, rows: QuerySet[Any], code_of: Callable[[Any], str]) -> None:
    batch: list[Any] = []
    for row in rows.iterator(chunk_size=BATCH):
        row.customer_code = code_of(row)
        if row.customer_code:
            batch.append(row)
        if len(batch) == BATCH:
            manager.bulk_update(batch, ["customer_code"], batch_size=BATCH)
            batch.clear()
    manager.bulk_update(batch, ["customer_code"], batch_size=BATCH)


def _fill_tenant(apps: Any, tenant_id: object) -> None:
    messages = apps.get_model("intake", "Message").objects
    handoffs = apps.get_model("intake", "Handoff").objects
    lines = apps.get_model("orders", "OrderLine").objects.filter(tenant_id=tenant_id)
    customers = apps.get_model("orders", "Customer").objects.filter(tenant_id=tenant_id)

    ordered: defaultdict[str, set[str]] = defaultdict(set)
    waiting: set[str] = set()  # 새 거래처를 기다리는 건: 이름이 같은 거래처가 있어도 잇지 않는다
    for message_id, code in lines.values_list("message_id", "customer_code").iterator():
        if code:
            ordered[message_id].add(code)
        else:
            waiting.add(message_id)
    named: defaultdict[str, set[str]] = defaultdict(set)
    for name, code in customers.values_list("name", "code").iterator():
        named[name].add(code)

    # `spec` 이 빈 묶음이 코드 업무(주문 흐름)다.
    _fill(
        messages,
        messages.filter(tenant_id=tenant_id, paste__spec={}).only("pk", "draft"),
        lambda m: _picked(m.draft) or _only(ordered.get(m.pk, set())),
    )

    def handed(h: Any) -> str:
        if h.message.customer_code:
            return str(h.message.customer_code)
        if h.message_id in waiting:
            return ""
        if h.to == HELD:
            name = str(h.message.draft.get("sender") or "")
        else:
            name = h.customer.split(" · ")[0]
        return _only(named.get(name, set())) if name else ""

    found = handoffs.filter(tenant_id=tenant_id).select_related("message")
    _fill(
        handoffs,
        found.only("pk", "to", "customer", "message__customer_code", "message__draft"),
        handed,
    )


def fill(apps: Any, schema_editor: Any) -> None:
    messages = apps.get_model("intake", "Message").objects
    for tenant_id in messages.order_by().values_list("tenant_id", flat=True).distinct():
        _fill_tenant(apps, tenant_id)


class Migration(migrations.Migration):
    dependencies = [
        ("intake", "0017_proposal_ledger"),
        # 손으로 적은 의존: 채우기가 옛 칸을 지운 뒤의 거래처 모형을 읽는다.
        ("orders", "0003_drop_customer_columns"),
        ("kit_core", "0006_slot_binding"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AddField(
            model_name="handoff",
            name="customer_code",
            field=models.CharField(blank=True, max_length=32),
        ),
        migrations.AddField(
            model_name="message",
            name="customer_code",
            field=models.CharField(blank=True, max_length=32),
        ),
        migrations.AddIndex(
            model_name="handoff",
            index=models.Index(
                fields=["tenant", "customer_code"], name="intake_hand_tenant__6205ec_idx"
            ),
        ),
        migrations.AddIndex(
            model_name="message",
            index=models.Index(
                fields=["tenant", "customer_code"], name="intake_mess_tenant__78a49d_idx"
            ),
        ),
        migrations.RunPython(fill, migrations.RunPython.noop),
    ]
