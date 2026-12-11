"""거래처 고정 칸(`kind`·`village`·`sales`)의 값을 추가 칸(`extra:<이름>`)으로 옮기고, 되돌린다.

옮기기: 장부 맞춤의 칸 이름을 장부 머리로 바꾸고 옛 이름을 `migrated_from` 에 적는다 → 바뀐
테넌트의 거래처 맞춤 판을 올린다(도우미가 맞춤을 다시 받는다) → 사본 줄의 키를 바꾼다 →
`orders.Customer` 의 옛 값을 같은 이름으로 `extra` 에 넣는다. 확인 전 제안은 지운다.

되돌리기: `migrated_from` 이 있는 줄만 옛 칸으로 돌아간다. 그 밖의 추가 칸은 옛 모형에 자리가
없어 맞추지 않음이 되고 사본에서 빠진다. 판은 다시 올린다.
"""

from collections.abc import Callable
from typing import Any

from django.db import migrations
from django.db.models import Max, QuerySet

SHEET = "customers"
PREFIX = "extra:"
NAME_LIMIT = 58  # `ColumnMap.model_field` 64자에서 `extra:` 를 뺀 길이
# 옛 칸 → (머리가 없을 때의 추가 칸 이름, 옛 칸 길이)
OLD = {"kind": ("구분", 32), "village": ("마을", 100), "sales": ("담당영업", 100)}
BATCH = 1000


def _unused(name: str, taken: set[str]) -> str:
    found, n = name, 1
    while found in taken:
        n += 1
        found = f"{name} {n}"
    return found


def _fill_unmapped(names: dict[str, str]) -> dict[str, str]:
    """맞춤에 없는 옛 칸에 기본 이름을 준다. 맞춘 칸이 이미 쓰는 이름은 피한다."""
    full = dict(names)
    for old, (default, _) in OLD.items():
        if old not in full:
            full[old] = _unused(default, set(full.values()))
    return full


def _tenants(apps: Any) -> list[int | str]:
    maps = apps.get_model("connector", "ColumnMap").objects.filter(kind=SHEET)
    customers = apps.get_model("orders", "Customer").objects.all()
    return sorted(
        set(maps.values_list("tenant_id", flat=True))
        | set(customers.order_by().values_list("tenant_id", flat=True).distinct())
    )


def _bump(apps: Any, tenant_id: object) -> None:
    """거래처 맞춤의 판을 테넌트의 가장 큰 판 다음으로. 확인 전(판 0)은 그대로 둔다."""
    bindings = apps.get_model("connector", "SheetBinding").objects.filter(tenant_id=tenant_id)
    last = bindings.aggregate(last=Max("version"))["last"] or 0
    bindings.filter(kind=SHEET, version__gt=0).update(version=last + 1)


def _rewrite(queryset: QuerySet[Any], fields: list[str], change: Callable[[Any], bool]) -> None:
    """줄마다 `change` 를 부르고, 참을 돌려준 줄을 묶어 저장한다."""
    batch: list[Any] = []
    for item in queryset.iterator(chunk_size=BATCH):
        if change(item):
            batch.append(item)
        if len(batch) == BATCH:
            queryset.model.objects.bulk_update(batch, fields)
            batch = []
    if batch:
        queryset.model.objects.bulk_update(batch, fields)


def _rewrite_snapshot(
    apps: Any, tenant_id: object, convert: Callable[[dict[str, Any]], dict[str, Any]]
) -> None:
    rows = apps.get_model("connector", "SnapshotRow").objects.filter(
        tenant_id=tenant_id, snapshot__sheet=SHEET
    )

    def change(row: Any) -> bool:
        values = convert(row.values)
        changed = bool(values != row.values)
        row.values = values
        return changed

    _rewrite(rows, ["values"], change)


def _rename_columns(apps: Any, tenant_id: object) -> dict[str, str]:
    """확인된 맞춤의 옛 칸을 `extra:<이름>` 으로. 옛 칸 → 새 이름을 돌려준다."""
    maps = apps.get_model("connector", "ColumnMap").objects.filter(tenant_id=tenant_id, kind=SHEET)
    # 추가 칸은 제안하지 않는다 — 옛 칸을 가리키는 제안은 남길 자리가 없다.
    maps.filter(model_field__in=OLD, confirmed_at__isnull=True).delete()
    extras = maps.filter(model_field__startswith=PREFIX).values_list("model_field", flat=True)
    taken = {field.removeprefix(PREFIX) for field in extras}
    names: dict[str, str] = {}
    for old, (default, _) in OLD.items():
        found = maps.filter(model_field=old).first()
        if found is None:
            continue
        name = found.header.strip()[:NAME_LIMIT].rstrip()
        if not name or name in taken:
            name = _unused(default, taken)
        taken.add(name)
        names[old] = name
        found.model_field, found.migrated_from = PREFIX + name, old
        found.save(update_fields=["model_field", "migrated_from"])
    return names


def forward(apps: Any, schema_editor: object) -> None:
    Customer = apps.get_model("orders", "Customer")
    for tenant_id in _tenants(apps):
        names = _rename_columns(apps, tenant_id)
        if names:
            _bump(apps, tenant_id)
            keys = {old: PREFIX + name for old, name in names.items()}

            def rename(values: dict[str, Any], keys: dict[str, str] = keys) -> dict[str, Any]:
                return {keys.get(k, k): v for k, v in values.items()}

            _rewrite_snapshot(apps, tenant_id, rename)
        full = _fill_unmapped(names)

        def move(customer: Any, full: dict[str, str] = full) -> bool:
            customer.extra = {
                full[old]: getattr(customer, old) for old in OLD if getattr(customer, old)
            }
            return bool(customer.extra)

        _rewrite(Customer.objects.filter(tenant_id=tenant_id), ["extra"], move)


def _restore_columns(apps: Any, tenant_id: object) -> dict[str, str]:
    """맞춤의 추가 칸을 옛 모형으로. 옛 칸 → 그 값이 담긴 추가 칸 이름을 돌려준다."""
    maps = apps.get_model("connector", "ColumnMap").objects.filter(tenant_id=tenant_id, kind=SHEET)
    migrated = list(maps.exclude(migrated_from=""))
    added = maps.filter(migrated_from="", model_field__startswith=PREFIX)
    names = {m.migrated_from: m.model_field.removeprefix(PREFIX) for m in migrated}
    new_names = {
        field.removeprefix(PREFIX) for field in added.values_list("model_field", flat=True)
    }
    # 배포 뒤 새로 고른 추가 칸의 값은 이름이 기본 이름과 같아도 옛 칸에 넣지 않는다.
    full = {old: name for old, name in _fill_unmapped(names).items() if name not in new_names}
    dropped = added.update(model_field="")
    for found in migrated:
        found.model_field, found.migrated_from = found.migrated_from, ""
        found.save(update_fields=["model_field", "migrated_from"])
    maps.exclude(role="").update(role="")
    if migrated or dropped:
        _bump(apps, tenant_id)
    return full


def _cut(value: object, limit: int) -> object:
    return value[:limit] if isinstance(value, str) else value


def backward(apps: Any, schema_editor: object) -> None:
    Customer = apps.get_model("orders", "Customer")
    for tenant_id in _tenants(apps):
        full = _restore_columns(apps, tenant_id)
        back = {PREFIX + name: old for old, name in full.items()}

        def convert(values: dict[str, Any], back: dict[str, str] = back) -> dict[str, Any]:
            out: dict[str, Any] = {}
            for key, value in values.items():
                if key in back:
                    out[back[key]] = _cut(value, OLD[back[key]][1])
                elif not key.startswith(PREFIX):
                    out[key] = value
            return out

        _rewrite_snapshot(apps, tenant_id, convert)

        def restore(customer: Any, full: dict[str, str] = full) -> bool:
            for old, (_, limit) in OLD.items():
                value = customer.extra.get(full[old], "") if old in full else ""
                setattr(customer, old, str(value)[:limit])
            return True

        _rewrite(Customer.objects.filter(tenant_id=tenant_id), list(OLD), restore)


class Migration(migrations.Migration):
    dependencies = [
        ("connector", "0008_columnmap_role"),
        # 손으로 적은 의존: `orders.Customer.extra` 가 있어야 값을 옮긴다.
        ("orders", "0002_customer_extra"),
    ]

    operations = [
        migrations.RunPython(forward, backward),
    ]
