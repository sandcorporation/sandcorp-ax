"""옛 화면의 카드 폼은 그 사이 바뀐 초안을 덮지 않는다(#383)."""

from sandcorp_kit.core.context import with_tenant

from accounts.testing import Seat
from intake.models import Message
from orders.tests.test_customers import (
    HEAD,
    PHONED,
    _card,
    _fresh,
    _load,
    _page,
    _paste,
    _screen,
    _state,
    _step,
)

TWO = PHONED + "\n석회고토 3포"
STALE = "초안이 그 사이 바뀌어 저장하지 않았습니다"


def _press(who: Seat, m: Message, form: dict[str, str], action: str):  # type: ignore[no-untyped-def]
    return who.client.post(who.url(f"m/{m.pk}/"), form | {"action": action})


def test_add_line_sent_twice_drops_the_line_once(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    _load(a)
    (m,) = _paste(a, TWO)
    form = _card(a, m, 0)  # 1줄 빼기를 고른 화면 — 하나 빼고 하나 더해 줄 수는 그대로다
    assert _press(a, m, form, "add_line").status_code == 303
    once = _fresh(a, m).draft
    assert [x["raw"] for x in once["lines"]] == ["석회고토 3포", ""]
    assert once["note"].startswith("뺀 줄: 상토 10포")
    assert _press(a, m, form, "add_line").status_code == 303
    assert _fresh(a, m).draft == once
    assert STALE in _page(a, m)


def test_add_line_from_another_tab_keeps_the_matched_customer(
    two_tenants: tuple[Seat, Seat],
) -> None:
    a, _ = two_tenants
    _load(a)
    _paste(a, PHONED)
    first, second = _paste(a, HEAD + "[길동농장] [오전 9:05] 상토 5포 010-0000-1007")
    stale = _card(a, second)  # 맞추기 전에 열어 둔 탭
    assert _step(a, first, "same", candidate="C007", **_card(a, first)).status_code == 303
    matched = _fresh(a, second).draft
    assert matched["customer"]["code"] == "C007"
    assert _press(a, second, stale, "add_line").status_code == 303
    assert _fresh(a, second).draft == matched


def test_after_a_blocked_confirm_a_match_without_a_pick_sent_twice_keeps_the_text(
    two_tenants: tuple[Seat, Seat],
) -> None:
    a, _ = two_tenants
    _load(a)
    (m,) = _paste(a, TWO)
    blocked = _press(a, m, _card(a, m, 0), "confirm")
    assert blocked.status_code == 400 and "빈 칸: 거래처" in blocked.content.decode()
    form = _screen(blocked.content.decode())  # 뺀 줄 없이, 줄 번호(at-0)를 싣고 다시 그린 화면
    assert _step(a, m, "other", other="", **form).status_code == 400
    once = _fresh(a, m).draft
    assert [x["raw"] for x in once["lines"]] == ["석회고토 3포"]  # 처음 한 번은 남긴다(#378)
    assert _step(a, m, "other", other="", **form).status_code == 303
    assert _fresh(a, m).draft == once


def test_confirm_from_an_old_tab_is_not_taken(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    _load(a)
    _paste(a, PHONED)
    (m,) = _paste(a, HEAD + "[편옥자] [오전 9:05] 석회고토 3포")[1:]
    old = _screen(_page(a, m))
    assert _press(a, m, old | {"note": "후문"}, "add_line").status_code == 303
    now = _fresh(a, m).draft
    assert _press(a, m, old, "confirm").status_code == 303
    assert _state(a, m) == "pending" and _fresh(a, m).draft == now
    assert _press(a, m, _screen(_page(a, m)) | {"drop-1": "1"}, "confirm").status_code == 303
    assert _state(a, m) == "confirmed"
    with with_tenant(a.tenant):
        assert Message.objects.get(pk=m.pk).draft["note"].startswith("후문")
