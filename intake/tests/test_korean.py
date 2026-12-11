import pytest

from intake import korean
from intake.templatetags.intake_tags import euro


@pytest.mark.parametrize(
    ("word", "out"),
    [
        ("경리", "경리로"),
        ("상담팀", "상담팀으로"),
        ("보류", "보류로"),
        ("오후", "오후로"),
        ("서울", "서울로"),
    ],
)
def test_euro_follows_final_consonant(word: str, out: str) -> None:
    assert euro(word) == out
    assert korean.ro(word) == out.removeprefix(word)
