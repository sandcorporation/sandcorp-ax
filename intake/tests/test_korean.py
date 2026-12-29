import pytest

from accounts import korean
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


@pytest.mark.parametrize(
    ("code", "particles"),
    [
        ("C0042", ("는", "가", "를", "와")),  # 이 → 받침 없음
        ("C200", ("은", "이", "을", "과")),  # 영 → 받침 있음
        ("C017", ("은", "이", "을", "과")),  # 칠
        ("C001", ("은", "이", "을", "과")),  # 일
        ("농원", ("은", "이", "을", "과")),
        ("들녘", ("은", "이", "을", "과")),
        ("거래처", ("는", "가", "를", "와")),
    ],
)
def test_particles_follow_how_codes_and_names_are_read(
    code: str, particles: tuple[str, str, str, str]
) -> None:
    got = (korean.eun(code), korean.i(code), korean.eul(code), korean.gwa(code))
    assert got == particles
