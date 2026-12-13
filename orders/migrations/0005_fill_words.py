"""옛 값(`Product.aliases`·`UnitMemory`·`VagueWord`)을 단어지도(`Word`)로 옮긴다. 옛 표·열은 둔다.

- 다른 이름 → 전체 층의 단가표 말.
- 환산 기억 → 그 거래처의 단위 줄. 「반」 단위는 해석기도 쓰지 않던 것이라 옮기지 않는다(#329).
- 애매한 말 → 전체 층의 직원 말(단가표를 다시 올려도 남는다). 글자 그대로이거나 그것을 `|` 로 이은
  것만 옮기고, 나머지(후보 없는 것 포함)는 개수와 말을 낸다.

두 번 돌아도 같다: 이미 있는 줄(지운 것 포함)은 유일 제약이 막는다.
"""

from typing import Any

from django.db import migrations

REGEX = set(".^$*+?{}[]\\()")


def _key(word: str) -> str:
    return "".join(word.split()).casefold()


def _literals(pattern: str) -> list[str]:
    words = pattern.split("|")
    if any(not w.strip() or set(w) & REGEX for w in words):
        return []
    return words


def forward(apps: Any, schema_editor: object) -> None:
    Word = apps.get_model("orders", "Word")
    rows: list[Any] = []

    def add(
        tenant_id: str, word: str, code: str, source: str, kind: str = "item", **unit: Any
    ) -> bool:
        said = word.strip()
        key = _key(said)
        if not key or max(len(said), len(key)) > 200 or not 0 < len(code) <= 32:
            return False  # 칸에 담기지 않는다
        row = Word(tenant_id=tenant_id, kind=kind, word=said, key=key, code=code, source=source)
        for name, value in unit.items():
            setattr(row, name, value)
        rows.append(row)
        return True

    for p in apps.get_model("orders", "Product")._base_manager.order_by("tenant_id", "code"):
        for word in p.aliases:
            add(p.tenant_id, str(word), p.code, "sheet")

    for m in apps.get_model("orders", "UnitMemory")._base_manager.order_by("tenant_id", "key"):
        parts = m.key.split("|", 2)
        if len(parts) != 3:
            continue
        customer, item, unit = parts
        if not (0 < len(customer) <= 32 and 0 < len(item) <= 32) or "반" in unit:
            continue
        add(
            m.tenant_id, unit, m.unit, "staff", "unit",
            customer=customer, item=item, ratio=round(m.ratio, 6),
        )  # fmt: skip

    unmoved: dict[str, list[str]] = {}
    vague = apps.get_model("orders", "VagueWord")._base_manager.order_by("tenant_id", "position")
    for v in vague:
        moved = [
            add(v.tenant_id, word, str(code), "staff")
            for word in _literals(v.pattern)
            for code in v.candidates
        ]
        if not moved or not all(moved):
            unmoved.setdefault(v.tenant_id, []).append(v.pattern)

    Word._base_manager.bulk_create(rows, batch_size=1000, ignore_conflicts=True)
    for tenant_id, patterns in unmoved.items():
        said = ", ".join(f"「{p}」" for p in patterns)
        print(f"\n단어지도: 테넌트 {tenant_id} 의 애매한 말 {len(patterns)}개를 못 옮김: {said}")


class Migration(migrations.Migration):
    dependencies = [("orders", "0004_word")]

    operations = [migrations.RunPython(forward, migrations.RunPython.noop)]
