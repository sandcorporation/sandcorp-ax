"""「중복 의심」 미리 알리기(#403): 품목이 안 정해진 줄은 후보로, 확인 전인 같은 글은 그 자체로
알린다. 확인을 막는 것은 지금처럼 정해진 품목뿐이다."""

from collections.abc import Sequence

import pytest
from sandcorp_kit.core.context import with_tenant

from accounts.testing import Seat
from intake.models import Message
from orders import flow
from orders.tests import test_confirm_box as box

pytestmark = pytest.mark.usefixtures("recorded_drafts")

SAME_TEXT = "같은 글이 확인 전에 또 있습니다"
FLAG = "중복 의심"
VAGUE = "[방순임] [오전 9:00] 비료 10포"  # 「비료」 — 해석 후보 F01·F02
BY_AI = "[방순임] [오전 9:00] 그거 10포"  # 해석 후보 없음 — AI 후보로만


def _paste(who: Seat, text: str) -> Message:
    assert who.client.post(who.url(), {"text": text}).status_code == 303
    return box._messages(who)[-1]


def _open(who: Seat, m: Message) -> str:
    return who.client.get(who.url(f"?m={m.pk}")).content.decode()


def _ai(who: Seat, m: Message, code: str) -> None:
    with with_tenant(who.tenant):
        Message.objects.filter(pk=m.pk).update(ai={"lines": {"0": {"code": [code]}}})


def _state(who: Seat, m: Message) -> str:
    with with_tenant(who.tenant):
        return Message.objects.get(pk=m.pk).state


def _ordered(who: Seat, text: str, code: str) -> Message:
    """같은 글을 붙여 품목을 골라 확인한 첫 건."""
    m = _paste(who, text)
    form = box._form(m, **{"code-0": code})
    assert who.client.post(who.url(f"m/{m.pk}/"), form).status_code == 303
    assert _state(who, m) == Message.State.CONFIRMED
    return m


@pytest.mark.parametrize(("text", "hint"), [(VAGUE, ""), (BY_AI, "F01")], ids=["parser", "ai"])
def test_an_undecided_line_warns_by_its_candidates(
    two_tenants: tuple[Seat, Seat], text: str, hint: str
) -> None:
    a, _ = two_tenants
    box._load(a)
    _ordered(a, text, "F01")

    again = _paste(a, text)
    if hint:
        _ai(a, again, hint)
    assert again.draft["lines"][0]["code"] is None

    page = _open(a, again)
    assert FLAG in page and "들찬 복합비료 21-17-17 20kg 10포 [미출고]" in page
    assert 'name="dup-0"' not in page  # 정해진 품목이 아니면 「따로 넣기」를 묻지 않는다


def test_a_line_that_only_matches_by_candidate_is_not_blocked(
    two_tenants: tuple[Seat, Seat],
) -> None:
    a, _ = two_tenants
    box._load(a)
    _ordered(a, VAGUE, "F01")
    again = _paste(a, VAGUE)

    # 품목을 안 고르면 빈 칸만 말한다
    unpicked = a.client.post(a.url(f"m/{again.pk}/"), box._form(again)).content.decode()
    assert "1줄 품목" in unpicked and "장부에 같은 주문:" not in unpicked
    # 후보 가운데 다른 품목을 고르면 「따로 넣기」 없이 확인된다
    other = a.client.post(a.url(f"m/{again.pk}/"), box._form(again, **{"code-0": "F02"}))
    assert other.status_code == 303 and _state(a, again) == Message.State.CONFIRMED


def test_picking_the_matching_candidate_is_still_blocked(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    box._load(a)
    _ordered(a, VAGUE, "F01")
    again = _paste(a, VAGUE)

    res = a.client.post(a.url(f"m/{again.pk}/"), box._form(again, **{"code-0": "F01"}))
    assert "장부에 같은 주문:" in res.content.decode()
    assert _state(a, again) == Message.State.PENDING


def test_the_same_text_waiting_twice_is_flagged_on_both(two_tenants: tuple[Seat, Seat]) -> None:
    a, b = two_tenants
    box._load(a)
    box._load(b)
    first = _paste(a, VAGUE)
    assert SAME_TEXT not in _open(a, first) and FLAG not in _open(a, first)
    _paste(b, VAGUE)  # 다른 테넌트의 같은 글은 세지 않는다
    assert SAME_TEXT not in _open(a, first)

    second = _paste(a, VAGUE + "\n")
    for m in (first, second):
        page = _open(a, m)
        assert SAME_TEXT in page and FLAG in page
    # 확인은 막지 않는다
    res = a.client.post(a.url(f"m/{second.pk}/"), box._form(second, **{"code-0": "F02"}))
    assert res.status_code == 303 and _state(a, second) == Message.State.CONFIRMED
    assert SAME_TEXT not in _open(a, first)  # 확인한 건은 「확인 전」이 아니다


def test_a_skipped_twin_is_not_counted(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    box._load(a)
    first, second = _paste(a, VAGUE), _paste(a, VAGUE)
    assert a.client.post(a.url(f"m/{second.pk}/"), {"action": "skip"}).status_code == 303
    assert _state(a, second) == Message.State.SKIPPED
    assert SAME_TEXT not in _open(a, first)


def test_a_case_handled_while_the_screen_opens_does_not_break_it(
    two_tenants: tuple[Seat, Seat], monkeypatch: pytest.MonkeyPatch
) -> None:
    """목록을 읽은 뒤 다른 사람이 그 건을 버려도 화면이 열린다."""
    a, _ = two_tenants
    box._load(a)
    m = _paste(a, VAGUE)
    real = flow._resent

    def handled_meanwhile(key: str, messages: Sequence[Message]) -> set[str]:
        Message.objects.filter(pk=m.pk).update(state=Message.State.SKIPPED)
        return real(key, messages)

    monkeypatch.setattr(flow, "_resent", handled_meanwhile)
    assert SAME_TEXT not in _open(a, m)


@pytest.mark.parametrize(
    "texts",
    [
        ["상토 10포", "상토 10포"],  # 보낸 사람이 비면 같다고 보지 않는다
        # 한 글을 여러 건으로 나눈 형제 건
        ["[방순임] [오전 9:00] 상토 10포\n[선우길] [오전 9:00] 상토 2포\n"
         "[방순임] [오전 9:00] 상토 10포"],
    ],
    ids=["no_sender", "siblings"],
)  # fmt: skip
def test_what_is_not_called_the_same_text(two_tenants: tuple[Seat, Seat], texts: list[str]) -> None:
    a, _ = two_tenants
    box._load(a)
    for text in texts:
        _paste(a, text)
    for m in box._messages(a):
        assert SAME_TEXT not in _open(a, m)
