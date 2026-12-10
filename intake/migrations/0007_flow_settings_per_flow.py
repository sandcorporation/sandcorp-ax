"""`FlowSettings` 유일 (tenant) → (tenant, flow): 기존 줄은 그 테넌트가 고른 지금 흐름의 줄이 된다.

옛 줄의 `flow` 는 테넌트가 고른 흐름이고, 빈 값이면 등록된 첫 흐름(이때 코드 업무는 주문 하나)이었다.
되돌리기는 테넌트마다 한 줄만 남긴다 — 켜진 줄 가운데 먼저 만든 것, 없으면 먼저 만든 줄.
"""

from django.apps.registry import Apps
from django.db import migrations
from django.db.backends.base.schema import BaseDatabaseSchemaEditor

FIRST_FLOW = "orders"  # 이 마이그레이션 때 등록된 첫(유일한) 코드 업무


def forward(apps: Apps, schema_editor: BaseDatabaseSchemaEditor) -> None:
    FlowSettings = apps.get_model("intake", "FlowSettings")
    FlowSettings._base_manager.filter(flow="").update(flow=FIRST_FLOW)


def backward(apps: Apps, schema_editor: BaseDatabaseSchemaEditor) -> None:
    FlowSettings = apps.get_model("intake", "FlowSettings")
    rows = FlowSettings._base_manager.order_by("tenant_id", "-enabled", "id")
    kept: set[object] = set()
    extra: list[int] = []
    for row in rows:
        if row.tenant_id in kept:
            extra.append(row.pk)
        else:
            kept.add(row.tenant_id)
    FlowSettings._base_manager.filter(pk__in=extra).delete()


class Migration(migrations.Migration):
    dependencies = [("intake", "0006_flow_defs")]

    operations = [migrations.RunPython(forward, backward)]
