"""확인할 건의 거래처 부분: 제안 만들기·묶기, 같음·새 거래처, 등록 초안, 미룬 장부 쓰기."""

import json
import re
from html.parser import HTMLParser
from pathlib import Path

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import with_tenant

from accounts.testing import Seat, assert_isolated, seat
from connector.models import Helper, Snapshot, SnapshotRow, Write
from intake import card_hooks, flows
from intake.models import FlowSettings, Message
from orders import reference
from orders.models import OrderLine
from proposals.models import CustomerProposal, ProposalMessage

pytestmark = pytest.mark.usefixtures("recorded_drafts")

DATA = Path(__file__).parent / "data" / "reference.json"
HEAD = "--------------- 2026년 4월 14일 화요일 ---------------\n"
NEW = HEAD + "[들녘농원] [오전 9:00] 상토 10포"
AGAIN = HEAD + "[들녘농원] [오전 9:05] 상토 5포"


def _load(who: Seat) -> None:
    with with_tenant(who.tenant):
        reference.replace(json.loads(DATA.read_text()))
        FlowSettings.objects.create(flow="orders", ai_enabled=False)


def _paste(who: Seat, text: str = NEW) -> list[Message]:
    assert who.client.post(who.url(), {"text": text}).status_code == 303
    with with_tenant(who.tenant):
        return list(Message.objects.order_by("paste__pasted_at", "position"))


def _two(who: Seat) -> list[Message]:
    """같은 새 손님의 주문 둘."""
    _paste(who)
    return _paste(who, AGAIN)


def _proposal(who: Seat) -> CustomerProposal:
    with with_tenant(who.tenant):
        return CustomerProposal.objects.get()


def _fresh(who: Seat, m: Message) -> Message:
    with with_tenant(who.tenant):
        return Message.objects.get(pk=m.pk)


def _step(who: Seat, m: Message, step: str, **fields: str):  # type: ignore[no-untyped-def]
    return who.client.post(who.url(f"m/{m.pk}/customer/"), {"step": step, **fields})


def _confirm(who: Seat, m: Message):  # type: ignore[no-untyped-def]
    d = m.draft
    data = {
        "kind": d["kind"],
        "customer": d["customer"]["code"] or "",
        "lines": str(len(d["lines"])),
        "delivery_date": d["delivery_date"],
        "note": d["note"],
    }
    for i, line in enumerate(d["lines"]):
        data[f"code-{i}"] = line["code"] or ""
        data[f"qty-{i}"] = str(line["qty"])
        data[f"unit-{i}"] = line["unit"] or ""
    with with_tenant(who.tenant):
        data["draft-version"] = flows.version(m)
    return who.client.post(who.url(f"m/{m.pk}/"), data)


def _page(who: Seat, m: Message) -> str:
    return who.client.get(
        who.url(f"?m={m.pk}"), follow=True
    ).content.decode()  # 확인한 건은 건 읽기로 넘어간다


def _writes(who: Seat, m: Message) -> int:
    with with_tenant(who.tenant):
        return Write.objects.filter(message=m).count()


def _codes(who: Seat, m: Message) -> list[str]:
    with with_tenant(who.tenant):
        return list(OrderLine.objects.filter(message=m).values_list("customer_code", flat=True))


def _state(who: Seat, m: Message) -> str:
    with with_tenant(who.tenant):
        return Message.objects.get(pk=m.pk).state


def _tag(page: str, element_id: str) -> str:
    found = re.search(rf'<[a-z]+ id="{element_id}"[^>]*>', page)
    assert found, element_id
    return found[0]


def test_two_orders_from_one_new_customer_make_one_proposal(
    two_tenants: tuple[Seat, Seat],
) -> None:
    a, _ = two_tenants
    _load(a)
    first, second = _two(a)
    proposal = _proposal(a)
    assert (proposal.branch, proposal.state) == ("new", "proposed")
    with with_tenant(a.tenant):
        linked = set(ProposalMessage.objects.values_list("message_id", flat=True))
    assert linked == {first.pk, second.pk}
    page = _page(a, first)
    assert "묶인 건 2" in page and 'value="new"' in page and 'value="same"' not in page
    # 판단하기 전에는 거래처 없이 확인하지 못한다.
    assert _confirm(a, first).status_code == 400
    assert _state(a, first) == "pending"


def test_same_phone_is_offered_and_same_picks_that_customer(
    two_tenants: tuple[Seat, Seat],
) -> None:
    a, _ = two_tenants
    _load(a)
    (m,) = _paste(a, HEAD + "[길동농장] [오전 9:00] 상토 10포 010-0000-1007")
    assert _proposal(a).branch == "same"
    page = _page(a, m)
    assert "선우길(C007)과 같음" in page and 'aria-label="선우길과 같음"' in page
    assert _step(a, m, "same", candidate="C007").status_code == 303
    assert _proposal(a).state == "matched"
    assert _fresh(a, m).draft["customer"]["code"] == "C007"
    # 남이 늦게 누르면 앞의 결과를 알림으로 받는다(같은 사람의 두 번 누르기는 #395).
    other = seat(a.tenant.slug, email="second@example.test")
    assert _step(other, m, "same", candidate="C007").status_code == 303
    assert "이미 맞춤 끝" in _page(other, m)


PHONED = HEAD + "[길동농장] [오전 9:00] 상토 10포 010-0000-1007"


class _DraftForm(HTMLParser):
    """화면의 초안 폼이 보낼 값(브라우저의 FormData)."""

    def __init__(self) -> None:
        super().__init__()
        self.data: dict[str, str] = {}
        self.inside, self.select, self.first = False, "", False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = dict(attrs)
        if tag == "form":
            self.inside = a.get("aria-label") == "초안"
        if not self.inside:
            return
        name, value = a.get("name") or "", a.get("value") or ""
        checkable = a.get("type") in ("checkbox", "radio")
        if tag == "input" and name and (not checkable or "checked" in a):
            self.data[name] = value
        elif tag == "select":
            self.select, self.first = name, True
        elif tag == "option" and self.select:
            if self.first or "selected" in a:
                self.data[self.select] = value
            self.first = False

    def handle_endtag(self, tag: str) -> None:
        if tag == "form":
            self.inside = False
        elif tag == "select":
            self.select = ""


def _screen(page: str) -> dict[str, str]:
    form = _DraftForm()
    form.feed(page)
    return form.data


def _card(who: Seat, m: Message, *drop: int) -> dict[str, str]:
    """거래처 단추를 누를 때 함께 가는 주문 칸(ax.js) — 지금 연 화면의 값."""
    return _screen(_page(who, m)) | {f"drop-{i}": "1" for i in drop}


def _kept(who: Seat, m: Message) -> tuple[str, str, int]:
    d = _fresh(who, m).draft
    return d["customer"]["code"], d["note"], len(d["lines"])


def test_sending_same_twice_keeps_the_customer_and_the_dropped_line(
    two_tenants: tuple[Seat, Seat],
) -> None:
    a, _ = two_tenants
    _load(a)
    (m,) = _paste(a, PHONED + "\n석회고토 3포")
    form = _card(a, m, 0)
    assert _step(a, m, "same", candidate="C007", **form).status_code == 303
    once = _kept(a, m)
    assert once[0] == "C007" and once[2] == 1
    assert _step(a, m, "same", candidate="C007", **form).status_code == 303
    assert _kept(a, m) == once


def test_same_from_another_tab_after_matching_leaves_the_draft_alone(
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
    assert _step(a, second, "same", candidate="C007", **stale).status_code == 303
    assert "이미 맞춤 끝" in _page(a, second)
    assert _fresh(a, second).draft == matched


def test_a_wrong_input_sent_twice_drops_the_line_once(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    _load(a)
    (m,) = _paste(a, PHONED + "\n석회고토 3포")
    form = _card(a, m, 0)
    assert _step(a, m, "other", other="", **form).status_code == 400
    once = _fresh(a, m).draft
    assert len(once["lines"]) == 1  # 거래처만 고르면 되니 주문 칸은 남는다
    assert _step(a, m, "other", other="", **form).status_code == 303  # 옛 화면
    assert _fresh(a, m).draft == once


def test_an_empty_customer_on_the_card_does_not_clear_the_picked_one(
    two_tenants: tuple[Seat, Seat],
) -> None:
    a, _ = two_tenants
    _load(a)
    (m,) = _paste(a, PHONED)
    with with_tenant(a.tenant):
        row = Message.objects.get(pk=m.pk)
        row.draft = {**row.draft, "customer": {**row.draft["customer"], "code": "C007"}}
        flows.save_draft(row, [])
    assert _step(a, m, "new", **_card(a, m)).status_code == 303
    assert _fresh(a, m).draft["customer"]["code"] == "C007"


def test_confirmed_orders_wait_for_the_customer_then_write(
    two_tenants: tuple[Seat, Seat],
) -> None:
    a, _ = two_tenants
    _load(a)
    first, second = _two(a)
    assert _step(a, first, "new").status_code == 303
    assert _confirm(a, first).status_code == 303
    assert _state(a, first) == "confirmed"
    assert _codes(a, first) == [""] and _writes(a, first) == 0  # 확인 줄만, 장부 쓰기는 미룬다
    # 거래처를 아는 주문은 지금처럼 바로 쓴다.
    known = _paste(a, HEAD + "[선우길] [오전 9:30] 상토 3포")[-1]
    assert _confirm(a, known).status_code == 303
    assert _writes(a, known) == 1

    assert _step(a, second, "sameas", same_code="C007").status_code == 303
    assert _codes(a, first) == ["C007"] and _writes(a, first) == 1
    assert _state(a, second) == "pending"
    assert _confirm(a, _fresh(a, second)).status_code == 303
    assert _codes(a, second) == ["C007"] and _writes(a, second) == 1


def test_without_a_helper_only_writing_to_the_ledger_is_blocked(
    two_tenants: tuple[Seat, Seat],
) -> None:
    """시나리오 11."""
    a, _ = two_tenants
    _load(a)
    first, _second = _two(a)
    _step(a, first, "new")
    page = _page(a, first)
    assert "도우미 없음 · 장부에 등록한 뒤 다시 맞추기" in page
    assert 'value="write"' not in page
    for step in ("later", "sameas", "discard"):
        assert f'value="{step}"' in page
    fields = {"name": "들녘농원", "code": "C100"}
    assert _step(a, first, "write", **fields).status_code == 409
    assert _proposal(a).state == "draft"

    with with_tenant(a.tenant):
        Helper.objects.create(client_id="helper", seen_at=now())
    assert 'value="write"' in _page(a, first)

    assert _step(a, first, "later", **fields).status_code == 303
    proposal = _proposal(a)
    assert (proposal.state, proposal.waiting_code) == ("awaiting_copy", "C100")
    assert "사본 대기" in _page(a, first)


def test_errors_mark_the_fields_and_focus_the_first(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    _load(a)
    first, _second = _two(a)
    _step(a, first, "new")
    r = _step(a, first, "later", name="", code="")
    assert r.status_code == 400
    page = r.content.decode()
    name, code = _tag(page, "cust-name"), _tag(page, "cust-code")
    for tag, error in ((name, "cust-name-e"), (code, "cust-code-e")):
        assert 'aria-required="true"' in tag and 'aria-invalid="true"' in tag
        assert error in tag
        assert 'role="alert"' in _tag(page, error)
    assert " autofocus" in name and " autofocus" not in code
    page = _step(a, first, "later", name="들녘농원", code="").content.decode()
    assert " autofocus" in _tag(page, "cust-code")
    assert 'value="들녘농원"' in _tag(page, "cust-name")


def _head_alert(page: str) -> tuple[str, str]:
    """거래처 칸 머리의 알림 (여는 태그, 글)."""
    form = page[page.index("ax-cust") :]
    found = re.search(r'(<div role="alert"[^>]*>).*?<span>([^<]*)</span></div>', form, re.S)
    assert found, "머리 알림이 없다"
    return found[1], found[2]


def test_field_errors_are_also_said_at_the_head(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    _load(a)
    first, _second = _two(a)
    _step(a, first, "new")
    tag, text = _head_alert(_step(a, first, "later", name="", code="").content.decode())
    assert text == "이름을 적으세요 · 코드를 적으세요"
    assert "autofocus" not in tag  # 초점은 첫 오류 칸
    with with_tenant(a.tenant):
        snapshot = Snapshot.objects.create(sheet="customers", read_at=now(), digest="d")
        SnapshotRow.objects.create(snapshot=snapshot, row=2, key="C0042")
    r = _step(a, first, "later", name="들녘농원", code="C0042")
    assert _head_alert(r.content.decode())[1] == "코드 C0042는 이미 있습니다"


def test_discard_drops_the_orders_and_restore_proposes_again(
    two_tenants: tuple[Seat, Seat],
) -> None:
    a, _ = two_tenants
    _load(a)
    first, second = _two(a)
    _step(a, first, "new")
    _confirm(a, first)
    assert "되돌릴 수 없습니다" in _page(a, second)
    assert _step(a, second, "discard").status_code == 303
    assert _proposal(a).state == "discarded"
    assert [_state(a, m) for m in (first, second)] == ["skipped", "skipped"]
    assert _codes(a, first) == [] and _writes(a, first) == 0

    assert a.client.post(a.url(f"m/{first.pk}/"), {"action": "restore"}).status_code == 303
    with with_tenant(a.tenant):
        again = ProposalMessage.objects.get(message=first).proposal
    assert again.state == "proposed"


def test_a_case_closed_as_not_an_order_is_left_alone(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    _load(a)
    first, second = _two(a)
    other = {"kind": "other", "customer": "", "lines": "0", "delivery_date": "", "note": ""}
    with with_tenant(a.tenant):
        first.refresh_from_db()
        other["draft-version"] = flows.version(first)
    assert a.client.post(a.url(f"m/{first.pk}/"), other).status_code == 303
    _step(a, second, "new")
    assert _step(a, second, "discard").status_code == 303
    assert [_state(a, m) for m in (first, second)] == ["confirmed", "skipped"]


def test_staff_without_ledger_scope_and_other_tenant(db: None) -> None:
    mine = seat("rv-a", role="staff")
    other = seat("rv-b")
    _load(mine)
    _load(other)
    theirs = _paste(other, HEAD + "[비밀농원] [오전 9:00] 상토 10포")[0]
    assert_isolated(mine, ["", "api/messages"], ["비밀농원"])
    assert _step(mine, theirs, "new").status_code == 404
    assert _proposal(other).state == "proposed"

    first = _paste(mine)[0]
    assert _step(mine, first, "new").status_code == 303
    page = _page(mine, first)
    assert "거래처 장부 쓰기 권한 없음 · 같음으로 바꾸기만 가능" in page
    assert "readonly" in _tag(page, "cust-name")
    for step in ("write", "later", "discard"):
        assert f'value="{step}"' not in page
        assert _step(mine, first, step, name="들녘농원", code="C100").status_code == 403
    assert _step(mine, first, "sameas", same_code="C007").status_code == 303
    assert _proposal(mine).state == "matched"


def test_order_waiting_for_its_customer_is_counted_and_said(
    two_tenants: tuple[Seat, Seat],
) -> None:
    """장부에 아직 안 간 주문은 확인 알림이 말하고, 메뉴 「쓰기 상태」 수에 남는다(#231)."""
    a, _ = two_tenants
    _load(a)
    first, _second = _two(a)
    assert _menu_writes(a) == 0
    assert _step(a, first, "new").status_code == 303
    assert _menu_writes(a) == 1  # 열린 거래처 제안

    assert _confirm(a, first).status_code == 303
    assert "확인했습니다. 거래처 대기 — 장부에 아직 안 감" in a.client.get(a.url()).content.decode()
    assert _menu_writes(a) == 2  # 제안 + 거래처 대기 주문

    # 거래처를 아는 주문의 알림은 그대로다.
    known = _paste(a, HEAD + "[선우길] [오전 9:30] 상토 3포")[-1]
    assert _confirm(a, known).status_code == 303
    assert "장부에 아직 안 감" not in a.client.get(a.url()).content.decode()


def _menu_writes(who: Seat) -> int:
    nav = who.client.get(who.url()).context["nav"]
    return next(int(i.count) for group in nav for i in group.items if i.key == "writes")


def test_skipping_every_bundled_order_closes_the_proposal(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    _load(a)
    first, second = _two(a)
    assert a.client.post(a.url(f"m/{first.pk}/"), {"action": "skip"}).status_code == 303
    assert _proposal(a).state == "proposed"
    assert "묶인 건" not in _page(a, second)  # 하나만 남으면 묶였다는 말이 없다
    assert a.client.post(a.url(f"m/{second.pk}/"), {"action": "skip"}).status_code == 303
    assert _proposal(a).state == "discarded"
    # 버린 건을 되살리면 새로 판단한다
    assert a.client.post(a.url(f"m/{first.pk}/"), {"action": "restore"}).status_code == 303
    with with_tenant(a.tenant):
        assert CustomerProposal.objects.exclude(state="discarded").count() == 1


def test_skipping_locks_the_proposal_before_the_order_like_confirming(
    two_tenants: tuple[Seat, Seat],
) -> None:
    """버리기와 확인이 거꾸로 잠그면 서로 기다린다 — 둘 다 제안 → 건 차례."""
    a, _ = two_tenants
    _load(a)
    first, _second = _two(a)
    with CaptureQueriesContext(connection) as queries:
        assert a.client.post(a.url(f"m/{first.pk}/"), {"action": "skip"}).status_code == 303
    locks = [q["sql"] for q in queries if "FOR UPDATE" in q["sql"]]
    proposal = next(i for i, q in enumerate(locks) if 'FROM "proposals_customerproposal"' in q)
    order = next(i for i, q in enumerate(locks) if 'FROM "intake_message"' in q)
    assert proposal < order


def test_skipping_every_bundled_order_closes_a_draft_too(
    two_tenants: tuple[Seat, Seat],
) -> None:
    a, _ = two_tenants
    _load(a)
    first, second = _two(a)
    _step(a, first, "new")
    for m in (first, second):
        assert a.client.post(a.url(f"m/{m.pk}/"), {"action": "skip"}).status_code == 303
    assert _proposal(a).state == "discarded"


def test_bundling_redraws_the_card_already_sent(
    two_tenants: tuple[Seat, Seat], monkeypatch: pytest.MonkeyPatch
) -> None:
    a, _ = two_tenants
    _load(a)
    first = _paste(a)[0]
    seen: list[str] = []
    monkeypatch.setattr(card_hooks, "CARD_HOOKS", [lambda m: seen.append(m.pk)])
    _paste(a, AGAIN)
    assert first.pk in seen
