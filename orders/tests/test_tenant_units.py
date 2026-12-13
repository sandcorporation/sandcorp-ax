"""장부 수량 견주기의 단위(#285)."""

from orders import catalog
from orders import ledger as books

OFFICE = catalog.reference_from_dict({"products": [{"code": "1001", "name": "볼펜", "unit": "EA"}]})


def test_장부_수량의_단위_대소문자는_같은_것으로_견준다() -> None:
    assert books.qty_keys(OFFICE, 10, "ea", "1001") == ["10"]
