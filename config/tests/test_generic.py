"""도우미 없이 시작하기(#282)로 새로 생긴 코드에 농자재 전용 칸 이름·낱말이 없다."""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
NEW = [
    "accounts/tenants.py",
    "connector/cells.py",
    "connector/files.py",
    "connector/migrations/0010_ledger_file.py",
    "connector/migrations/0011_snapshot_source.py",
    "connector/migrations/0012_sheetbinding_from_csv.py",
    "orders/export.py",
    "intake/templates/intake/_copy_origin.html",
]
# 농자재 낱말·단위(수량 뒤의 「포」, 따옴표 속 단위)와 옛 고정 거래처 칸.
FARM_ONLY = re.compile(
    r"농자재|농가|농약|비료|퇴비|상토|말뚝|석회|작물|포대|\d\s?포(?![가-힣])|[\"']포[\"']"
    r"|마을|담당영업|\bvillage\b|\bsales\b"
)


@pytest.mark.parametrize("path", NEW)
def test_new_code_has_no_farm_words(path: str) -> None:
    assert FARM_ONLY.findall((ROOT / path).read_text()) == []
