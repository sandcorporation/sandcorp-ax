"""주문 흐름의 일: 장부(엑셀 사본 + 확인 주문 줄), 초안 만들기·고치기, 확인 결과 저장."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date
from decimal import Decimal
from typing import Any, cast

from django.contrib.auth.models import AbstractBaseUser, AbstractUser
from django.utils import timezone
from sandcorp_kit.core.ids import new_ulid

from connector import snapshots, writes
from intake import flows, printing
from intake.models import Message, Paste
from orders import draft as drafting
from orders import parser, reference, wordmap
from orders.models import OrderLine, UnitMemory

SHEET = "orders"  # 엑셀 주문장부 — 어댑터 시트 키
PENDING_CODE = "~new"  # 아직 코드가 없는 새 거래처를 확인 검사에서만 가리키는 값. 저장하지 않는다.


def _who(user: AbstractBaseUser) -> str:
    """주문 줄의 「받은 사람」: 사람 이름, 없으면 로그인 계정(#405). 열 길이에서 자른다."""
    name = user.get_full_name() if isinstance(user, AbstractUser) else ""
    return (name or user.get_username())[:100]


def _line_row(x: OrderLine) -> parser.Row:
    return parser.Row(
        id=x.ref,
        received_at=x.received_on.isoformat(),
        at=x.at,
        by=x.by,
        source=x.source,
        customer_name=x.customer_name,
        customer_code=x.customer_code,
        item_raw=x.item_raw,
        code=x.code,
        qty=parser.number(x.qty),
        unit=x.unit,
        price=x.price,
        delivery_date=x.delivery_on.isoformat() if x.delivery_on else "",
        status=x.status,
        check=x.asked,
        note=x.note,
    )


def _text(v: Any) -> str:
    return "" if v is None else str(v).strip()


def _sheet_row(key: str, v: dict[str, Any]) -> parser.Row | None:
    """엑셀 주문장부 사본 한 줄 → 장부 줄. 받은 날이 없으면 장부로 쓰지 않는다."""
    received = _text(v.get("received_at"))[:10]
    if not received:
        return None
    qty, price = _text(v.get("qty")), _text(v.get("price"))
    try:
        return parser.Row(
            id=key,
            received_at=received,
            at=_text(v.get("at")),
            by=_text(v.get("by")),
            source=_text(v.get("source")),
            customer_name=_text(v.get("customer_name")),
            customer_code=_text(v.get("customer_code")) or None,
            item_raw=_text(v.get("item_raw")),
            code=_text(v.get("code")) or None,
            qty=parser.number(qty) if qty else 0,
            unit=_text(v.get("unit")),
            price=parser.number(price) if price else None,
            delivery_date=_sheet_date(v.get("delivery_date")),
            status=_text(v.get("status")) or "정상",
            check=_text(v.get("check")),
            note=_text(v.get("note")),
            seq=_text(v.get("seq")),
            driver=_text(v.get("driver")),
            shipped=bool(v.get("shipped")),
        )
    except TypeError, ValueError:
        return None


def _overlaid(old: parser.Row, line: OrderLine) -> parser.Row:
    """사본 줄에 앱 확인분을 겹친다. 회차·기사·출고는 사본 것을 둔다. 단가도 사본 것이다 —
    엑셀에 아직 없는 단가는 단가 일감이 따로 챙긴다(#332)."""
    new = _line_row(line)
    new.seq, new.driver, new.shipped, new.price = old.seq, old.driver, old.shipped, old.price
    new.delivery_date = new.delivery_date or old.delivery_date  # 글 배송일(#376)
    new.unsynced = True
    return new


def ledger(twins: bool = False, loose: bool = False) -> tuple[list[parser.Row], set[str]]:
    """해석기 장부와 엑셀 사본에서 온 줄 id.

    장부 = 엑셀 주문장부 사본(id 가 있는 줄) + 아직 사본에 없는 확인 주문 줄(도우미가 있을 때
    「직접 넣음」으로 닫은 줄은 빼고 — 손으로 넣은 엑셀 줄이 그 주문이다). 사본에 있어도 앱에서
    고친 것이 아직 반영되지 않은 줄은 앱 값이다(`unsynced`) — 후보·확인·배차표가 같은 값을 본다.
    출력 여부와 「출력 뒤 변경」 표시는 엑셀이 아니라 출력 틀(`intake.printing`)에 남긴 값을 겹친다.
    엑셀에 같은 id 두 줄이면 첫 줄만 싣고, `twins` 면(배차표) 둘째 줄부터도 사본 차례에 싣는다.
    `loose` 면(중복·지난 주문 판정) 파일 사본의 id 없는 줄도 `anon` 줄로 싣는다.
    """
    rows: dict[str, parser.Row] = {}
    order: list[parser.Row] = []
    for key, values in snapshots.rows(SHEET):
        row = _sheet_row(key, values)
        if row is not None and (twins or key not in rows):
            rows.setdefault(key, row)
            order.append(row)
    sheet = set(rows)
    twice = snapshots.mismatches(SHEET)
    for row in order:
        row.mismatch = row.id in twice
    pending = OrderLine.objects.filter(ref__in=writes.pending_lines(SHEET) & sheet)
    lines = {x.ref: x for x in pending}
    for i, row in enumerate(order):
        if row.id in lines and not row.mismatch:
            order[i] = rows[row.id] = _overlaid(row, lines[row.id])
    for line in OrderLine.objects.exclude(ref__in=writes.helped_manual_lines()):
        row = rows.setdefault(line.ref, _line_row(line))
        # 엑셀에 쓴 줄: 주문장부에 누가·언제·출처 열이 없으면 사본엔 빈 값 — 확인 기록으로 채운다.
        row.at, row.by, row.source = row.at or line.at, row.by or line.by, row.source or line.source
    every = order + [r for key, r in rows.items() if key not in sheet]
    if loose:
        every += _anon_rows()
    printed = printing.printed(rows)
    changes = printing.changes(rows)
    for row in every:
        row.printed = row.printed or row.id in printed
        row.alert = changes.get(row.id, row.alert)
    return every, sheet


def _anon_rows() -> list[parser.Row]:
    out = []
    for pk, values in snapshots.unkeyed_file_rows(SHEET):
        row = _sheet_row(f"~{pk}", values)  # 임시 id — 새 사본이면 바뀌어 중복을 다시 묻는다
        if row is not None:
            row.anon = True
            out.append(row)
    return out


def draft_ledger() -> list[parser.Row]:
    """초안을 만들고 확인할 때의 장부 — id 없는 파일 줄까지."""
    return ledger(loose=True)[0]


def ledger_rows() -> list[parser.Row]:
    return ledger()[0]


def unit_memory() -> dict[str, parser.UnitMemo]:
    return {m.key: parser.UnitMemo(m.unit, m.ratio) for m in UnitMemory.objects.all()}


def parse(text: str, today: str) -> list[parser.Draft]:
    """붙여넣은 글을 메시지별로 나눠 문맥 테넌트의 기준 자료로 초안을 만든다."""
    ref, rows, memory = reference.current(), draft_ledger(), unit_memory()
    return [
        parser.parse(ref, part, today=today, ledger=rows, unit_memory=memory)
        for part in parser.split_paste(text, ref)
    ]


def drafts(paste: Paste) -> list[parser.Draft]:
    return parse(paste.text, timezone.localdate(paste.pasted_at).isoformat())


# ── 확인 ─────────────────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class LineEdit:
    code: str | None
    qty: parser.Number | None
    unit: str | None
    at: int  # 화면에 그린 초안의 몇째 줄인가(초안보다 크면 새 줄)


@dataclass(frozen=True)
class Edits:
    """확인할 건에서 사람이 고른·고친 값."""

    kind: parser.Kind
    customer: str | None
    lines: list[LineEdit]
    delivery_date: str
    note: str
    selected_links: list[str]
    dup_ok: dict[int, list[str]]
    lines_posted: bool = True  # 줄 칸을 보냈나(뺀 줄 빼고 남은 것이 `lines`)
    dropped: tuple[int, ...] = ()  # 「줄 빼기」를 고른 줄 번호
    answers: Mapping[str, str] = field(default_factory=dict)  # 물음 종류 → 고른 답
    picked: str = ""  # 배송일 물음에서 고른 날. 날짜 칸이 비었을 때 답이다


def fresh(draft: object) -> drafting.Draft | None:
    """AI·손으로 만든 새 초안이면 그 초안."""
    return draft if isinstance(draft, drafting.Draft) else None


def load(data: Mapping[str, Any]) -> parser.Draft:
    """저장한 초안 열기. 새 초안(`questions` 칸이 있다)은 `orders.draft` 자료형으로 연다 —
    칸 이름이 같아 해석기의 확인 검사가 그대로 돈다. 옛 자료형으로 열면 표시·근거가 사라진다."""
    if "questions" in data:
        return cast(parser.Draft, drafting.draft_from_dict(data))
    return parser.draft_from_dict(data)


def dump(draft: parser.Draft) -> dict[str, Any]:
    new = fresh(draft)
    return drafting.draft_to_dict(new) if new else parser.draft_to_dict(draft)


def new_line(draft: parser.Draft) -> parser.Line:
    return cast(parser.Line, drafting.Line()) if fresh(draft) else parser.Line()


def current_draft(
    message: Message,
    ref: parser.Reference | None = None,
    rows: list[parser.Row] | None = None,
) -> parser.Draft:
    """저장한 초안에 지금의 장부를 다시 맞춘다. 건 여럿이면 ref·rows 를 한 번만 읽어 넘긴다."""
    ref = ref or reference.current()
    rows = draft_ledger() if rows is None else rows
    draft = load(message.draft)
    if fresh(draft) is None and draft.asks is None and draft.kind == "order":
        # 물음과 저절로 채운 날만 다시 셈한다. 줄은 사람이 고쳤을 수 있어 읽지 않는다
        got = parser.read(ref, draft.text, draft.date)
        draft.asks = got.asks
        parser.share_places(draft.lines, got)
        if draft.date_guessed:
            draft.delivery_date, draft.date_flag = got.date, got.date_flag
    if draft.ref_past:
        draft.past_orders = parser.past_orders(ref, draft, rows)
    return parser.refresh_links(ref, draft, rows)


def _fix(line: drafting.Line, edit: LineEdit, before: Sequence[tuple[Any, ...]]) -> None:
    """직원이 고치거나 더한 칸을 남긴다 — 다시 읽기가 덮지 않는다."""
    found: list[str] = []
    if edit.at >= len(before):
        found.append("added")
    else:
        code, qty, unit = before[edit.at]
        if edit.code != code:
            found.append("code")
        if (edit.qty, edit.unit or None) != (qty, unit):
            found.append("qty")
    line.fixed = list(dict.fromkeys([*line.fixed, *found]))


def _quotes(line: drafting.Line) -> list[drafting.Source]:
    """뺀 줄이 차지하던 원문. 인용이 확인되지 않은 줄은 적힌 말로 남긴다."""
    quoted = [s for s in line.evidence.get("code", []) if s.quote]
    return quoted or ([drafting.Source(quote=line.raw)] if line.raw else [])


def apply_edits(draft: parser.Draft, edits: Edits) -> parser.Draft:
    ref, rows = reference.current(), draft_ledger()
    known = {r.id for r in rows}  # 폼이 보낸 줄 id 는 이 테넌트 장부에 있는 것만
    linkable = {r.id for r in rows if not r.anon and r.status != parser.CANCELLED}
    new = fresh(draft)
    if edits.kind != draft.kind:
        if new:  # 새 초안은 종류를 바꿔도 다시 읽지 않는다
            new.kind = edits.kind
            if new.kind in ("order", "change") and not new.lines:
                new.lines = [drafting.Line()]
            parser.refresh_links(ref, draft, rows)
        else:
            parser.set_kind(ref, draft, edits.kind, rows)
    # 거래처를 바꾸면 값이 따라 바뀌므로, 직원이 고쳤는지는 바꾸기 전 값과 견준다
    before = [(x.code, x.qty, x.unit) for x in draft.lines]
    if edits.customer != draft.customer.code:
        parser.set_customer(ref, draft, edits.customer, rows)
        if new:
            drafting.unmark(new, "customer")
    kept: list[parser.Line] = []
    for edit in edits.lines:
        line = draft.lines[edit.at] if edit.at < len(draft.lines) else new_line(draft)
        if new:
            _fix(cast(drafting.Line, line), edit, before)
        if edit.code != line.code:
            line.code = edit.code
            if line.qty_raw is not None:
                parser.apply_unit(ref, line, draft)
            if new:
                line.item_reason = ""
                drafting.unmark(cast(drafting.Line, line), "code")
        if new and edit.qty != line.qty:
            line.qty_reason = ""
            drafting.unmark(cast(drafting.Line, line), "qty")
        line.qty, line.unit = edit.qty, edit.unit or None
        line.dup_ok = [x for x in edits.dup_ok.get(edit.at, []) if x in known]
        kept.append(line)
    dropped = [draft.lines[at] for at in edits.dropped if at < len(draft.lines)]
    if edits.lines_posted:
        draft.lines = kept
    day = edits.delivery_date or (edits.picked if _offered(draft, edits.picked) else "")
    # 채운 날과 값이 같아도 변경에 실려 온 날짜는 사람이 넣은 것이다(화면이 채운 날은 비운다)
    if edits.kind == "change" or day != draft.delivery_date:
        draft.date_flag = ""
    if new and day != draft.delivery_date:
        drafting.unmark(new, "delivery")
    draft.delivery_date = day
    draft.note = edits.note
    for ask in draft.asks or ():  # 답 칸이 없는 폼은 저장한 답을 지우지 않는다
        if (answer := edits.answers.get(ask.kind, "")) in ask.options:
            ask.answer = answer
    parser.keep_dropped(draft, dropped, ref)
    if new:
        new.removed += [s for x in dropped for s in _quotes(cast(drafting.Line, x))]
    draft.selected_links = [x for x in edits.selected_links if x in linkable]
    return draft


def _offered(draft: parser.Draft, day: str) -> bool:
    ask = draft.date_ask
    return bool(ask and day in ask.options)


def _picked_issue(draft: parser.Draft, edits: Edits) -> list[parser.Missing]:
    """고른 날이 보기에 없거나 날짜 칸과 다르면 확인하지 않는다(#428)."""
    if draft.kind not in ("order", "change") or not edits.picked:
        return []
    if not _offered(draft, edits.picked):
        why = "보기에 없는 날"
    elif edits.delivery_date and edits.delivery_date != edits.picked:
        why = "고른 날과 날짜 칸이 다름"
    else:
        return []
    return [{"field": "ask.date", "msg": f"배송일({why})"}]


def _to_date(ymd: str) -> date | None:
    """날짜로 읽히지 않는 글(「4/15」「내일」)이면 비운다. 엑셀 칸의 글은 남는다(#376)."""
    try:
        return date.fromisoformat(ymd) if ymd else None
    except ValueError:
        return None


def _sheet_date(value: object) -> str:
    """날짜는 때를 떼고, 글은 자르지 않고 그대로."""
    text = _text(value)
    return text[:10] if _to_date(text[:10]) else text


def _save(row: parser.Row, message: Message) -> OrderLine:
    fields: dict[str, Any] = {
        "received_on": date.fromisoformat(row.received_at),
        "at": row.at,
        "source": row.source,
        "by": row.by,
        "customer_code": row.customer_code or "",
        "customer_name": row.customer_name,
        "item_raw": row.item_raw[:500],
        "code": row.code or "",
        "qty": Decimal(str(row.qty)),
        "unit": row.unit,
        "price": row.price,
        "delivery_on": _to_date(row.delivery_date),
        "status": row.status,
        "note": row.note[:500],
        "asked": row.check[:1000],
    }
    line, _ = OrderLine.objects.update_or_create(
        ref=row.id, defaults=fields, create_defaults={**fields, "message": message}
    )
    return line


def with_pending(
    ref: parser.Reference, draft: parser.Draft, name: str
) -> tuple[parser.Reference, parser.Draft]:
    """거래처 대기(새 거래처 등록 중)인 주문은 그 이름의 거래처가 있는 것으로 확인한다."""
    if not name or draft.kind != "order" or draft.customer.code:
        return ref, draft
    new = parser.Customer(PENDING_CODE, name)
    return (
        replace(ref, customers=(*ref.customers, new)),
        replace(draft, customer=parser.CustomerPick(PENDING_CODE)),
    )


def confirm(
    message: Message, edits: Edits, by: AbstractBaseUser, *, pending: str = ""
) -> flows.Confirmed:
    """확인: 빈 칸이 있으면 `parser.MissingFields`. 더하거나 고친 줄을 저장한다.

    `pending` 은 거래처 대기인 새 거래처 이름 — 줄은 거래처 코드 없이 저장한다.
    """
    ref, rows = reference.current(), draft_ledger()
    before = fresh(load(message.draft))
    draft = apply_edits(current_draft(message), edits)
    if issue := _picked_issue(draft, edits):
        raise parser.MissingFields(issue)
    message.draft = dump(draft)
    ref, draft = with_pending(ref, draft, pending)
    state = parser.State(ledger=rows, unit_memory=unit_memory())
    result = parser.confirm(ref, draft, state, by=_who(by))
    added: list[str] = []
    for row in result.added:
        row.id = new_ulid()
        if row.customer_code == PENDING_CODE:
            row.customer_code = None
        added.append(_save(row, message).ref)
    for row in result.changed:
        _save(row, message)
    for row in [*result.added, *result.changed]:
        if row.alert:
            printing.mark_changed(row.id, row.alert)
    for key, memo in result.state.unit_memory.items():
        if state.unit_memory.get(key) != memo and PENDING_CODE not in key:
            UnitMemory.objects.update_or_create(
                key=key, defaults={"unit": memo.unit, "ratio": float(memo.ratio)}
            )
    changed = [r.id for r in result.changed]
    after = fresh(draft)
    if before and after and after.kind in ("order", "change"):
        wordmap.learn(_checked(before, after, edits))
    return flows.Confirmed(
        data={"kind": draft.kind, "added": added, "changed": changed},
        writes=[*added, *changed],
        handoffs=[
            flows.HandoffNote(h.to, h.customer, h.text, h.reason) for h in result.state.handoffs
        ],
        done=result.done,
        new_customer=draft.customer.code == PENDING_CODE,
    )


def _checked(before: drafting.Draft, after: drafting.Draft, edits: Edits) -> wordmap.Checked:
    """확인한 새 초안에서 단어지도가 배울 것. `before` 는 읽어 저장해 둔 초안이다."""
    at = [e.at for e in edits.lines] if edits.lines_posted else list(range(len(after.lines)))
    lines = []
    for i, line in zip(at, after.lines, strict=False):
        old = before.lines[i] if i < len(before.lines) else drafting.Line()
        fixed = line.code != old.code
        lines.append(
            wordmap.Line(
                said=_said(line.evidence.get("code", [])),
                code=line.code or "",
                fixed=fixed,
                past=not fixed and old.marks.get("code", "").startswith(drafting.MARK_PAST),
                unit_said=line.unit_raw or "",
                qty_said=line.qty_raw,
                unit=line.unit or "",
                qty=line.qty,
            )
        )
    return wordmap.Checked(
        customer=after.customer.code or "",
        customer_said=_said(after.evidence.get("customer", [])),
        customer_fixed=after.customer.code != before.customer.code,
        lines=tuple(lines),
    )


def _said(sources: list[drafting.Source]) -> str:
    """원문 인용. 없으면 빈 글 — 근거 없는 값은 배우지 않는다."""
    return next((s.quote for s in sources if s.quote), "")
