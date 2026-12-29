"""주문 흐름: 확인할 건 틀(`intake`)에 꽂는 자리.

초안 칸(거래처·품목·수량·배송일), 파서, 후보(거래처·품목·「저번 거」·중복·단가), 변경·취소,
배송 문의 답, 엑셀 주문장부 쓰기 칸과 원래 줄(id) 찾기, 배차(출력)를 맡는다.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from decimal import Decimal
from typing import Any

from django.contrib.auth.base_user import AbstractBaseUser
from django.http import HttpRequest, QueryDict
from django.urls import reverse
from django.utils import timezone
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import current_tenant
from sandcorp_kit.core.principal import Principal

from axhelper.loop import norm
from connector import snapshots
from connector.cells import uncomma
from connector.models import Job
from intake import flows, shell, writes
from intake.models import Message, Paste
from orders import (
    confirming,
    context,
    customers,
    dispatch,
    intake_read,
    ledger_writes,
    reference,
    reread,
    services,
)
from orders import draft as drafting
from orders.catalog import Reference, customer_label, md, short_customer_label
from orders.check import Known, loose_lines, missed_lines
from orders.draft import KIND_LABEL, MAYBE_ITEM, CustomerPick, Draft, Link, Number, number
from orders.ledger import LINK_MANUAL, Row, needs_price, refresh_links, suspect_duplicates
from orders.models import Customer, OrderLine
from proposals.models import CustomerProposal, ProposalMessage
from proposals.services import WRITE_SCOPE


def _pending(message: Message) -> str:
    """거래처 대기면 그 새 거래처 이름."""
    proposal = customers.waiting(message.pk)
    return customers.name_of(proposal) if proposal else ""


@dataclass(frozen=True)
class Answer:
    """배송 문의에 답할 정보(읽기 전용): 주문, 배송일, 회차."""

    order: str
    delivery: str
    round: str


def _number(raw: str) -> Number | None:
    """수량 칸 글 → 수. 비었거나 수가 아니거나 장부에 담기지 않으면 빈 수량(#397)."""
    text = raw.strip()
    if not text:
        return None
    value = number(uncomma(text))  # 못 읽는 글은 NaN
    return value if abs(value) < confirming.QTY_LIMIT else None  # NaN 은 어떤 비교도 거짓이다


MAX_LINES = 500  # 폼이 보낸 줄 수의 상한. 읽은 품목 줄은 모두 저장한다(#442)


def edits(post: QueryDict) -> services.Edits:
    """확인할 건에서 사람이 고른·고친 값. 「이 줄 빼기」를 고른 줄은 뺀다."""
    kind = post.get("kind", "other")
    count = min(int(post.get("lines", "0") or 0), MAX_LINES)
    # 폼의 i 번째 줄이 저장한 초안의 몇 번째 줄인가 — 막힌 화면은 뺀 줄 없이 다시 그려 어긋난다
    at = [int(v) if (v := str(post.get(f"at-{i}", ""))).isdecimal() else i for i in range(count)]
    # 배포 전에 그린 막힌 화면은 뺀 줄 없이 저장한 줄 번호만 `gone` 으로 보낸다
    gone = {int(v) for v in post.getlist("gone") if v.isdecimal()}
    gone |= {at[i] for i in range(count) if post.get(f"drop-{i}")}
    return services.Edits(
        kind=kind if kind in KIND_LABEL else "other",  # type: ignore[arg-type]
        customer=post.get("customer_other") or post.get("customer") or None,
        lines=[
            services.LineEdit(
                code=post.get(f"code-{i}") or None,
                qty=_number(str(post.get(f"qty-{i}", ""))),
                unit=str(post.get(f"unit-{i}", "")).strip() or None,
                at=at[i],
                auto=str(post.get(f"auto-{i}", "")).strip(),
            )
            for i in range(count)
            if not post.get(f"drop-{i}")
        ],
        delivery_date=str(post.get("delivery_date", "")),
        picked=str(post.get("ask-date", "")),
        note=str(post.get("note", "")).strip(),
        selected_links=post.getlist("link"),
        dup_ok={at[i]: post.getlist(f"dup-{i}") for i in range(count)},
        lines_posted=count > 0 or bool(gone),  # 다 빼고 막힌 화면은 `gone` 만 보낸다
        dropped=tuple(sorted(gone - {at[i] for i in range(count) if not post.get(f"drop-{i}")})),
        answers={
            k.removeprefix("ask-"): str(post[k])
            for k in post
            if k.startswith("ask-") and k != "ask-date"
        },
    )


def card_edits(message: Message, post: QueryDict) -> services.Edits:
    """카드 폼의 `edits` — 모든 카드 단추가 거래처 칸을 여기서 읽는다(#398).

    거래처 칸이 안 왔거나(거래처를 기다리는 화면은 칸이 없다), 화면을 연 뒤 거래처만 맞춰졌고
    (`draft-customer`) 사람이 그 칸을 건드리지 않았으면 지금 거래처에 나머지를 얹는다(#385).
    그 밖의 빈 칸은 사람이 비운 것이다."""
    change = edits(post)
    seen = post.get("draft-customer")
    now = message.customer_code
    sent = "customer" in post or "customer_other" in post
    if sent and (seen is None or seen == now or (change.customer or "") != seen):
        return change
    change = replace(change, customer=now or None)
    if seen is None or seen == now:
        return change
    shown = {x["id"] for x in message.draft.get("links", [])}  # 옛 거래처의 주문은 잇지 않는다
    return replace(change, selected_links=[x for x in change.selected_links if x in shown])


def _auto_units(lines: Sequence[services.LineEdit]) -> dict[int, str]:
    """화면이 품목을 따라 채운 단위(ax.js) — 다시 그린 화면에서도 품목을 따라가게 돌려준다(#465).
    서버의 검사와 저장 값은 이것을 보지 않는다."""
    return {i: x.auto for i, x in enumerate(lines) if x.auto and x.auto == x.unit}


def _every_line(post: QueryDict) -> list[services.LineEdit]:
    """뺀 줄까지, 화면이 보낸 모든 줄의 값."""
    kept = post.copy()
    for name in [k for k in kept if k == "gone" or k.startswith("drop-")]:
        del kept[name]
    return edits(kept).lines


def _on_screen(missing: dict[str, str], left: Sequence[int]) -> dict[str, str]:
    """빈 칸 번호(`line0.` · 「1줄」)는 남긴 줄의 차례다 — 뺀 줄까지 그린 화면의 번호로 옮긴다."""
    k, _, cell = missing["field"].removeprefix("line").partition(".")
    if not k.isdecimal() or int(k) >= len(left):
        return missing
    i = left[int(k)]
    msg = missing["msg"].replace(f"{int(k) + 1}줄", f"{i + 1}줄", 1)
    return {"field": f"line{i}.{cell}", "msg": msg}


def panel_picks(post: QueryDict) -> dict[str, str]:
    """거래처 패널에서 고른 곳(ax.js 가 「확인」에 `panel-` 을 붙여 보낸다, #432)."""
    names = ("candidate", "other", "same_code")
    return {k: v for k in names if (v := str(post.get(f"panel-{k}", "")))}


def with_pick(change: services.Edits, post: QueryDict) -> tuple[services.Edits, str]:
    """패널에서 고른 거래처를 이 건의 거래처로 얹는다. 카드·패널의 고른 곳이 다르거나 장부에
    없으면 얹지 않고 까닭을 돌려준다. 묶인 다른 건과 제안은 건드리지 않는다."""
    picked = set(panel_picks(post).values())
    if not picked:
        return change, ""
    if change.customer:
        picked.add(change.customer)
    ref = reference.current()
    if len(picked) > 1:
        names = " / ".join(customer_label(ref, ref.customer(c)) or c for c in sorted(picked))
        return change, f"거래처가 서로 다름: {names}"
    (code,) = picked
    if not ref.customer(code):
        return change, f"장부에 없는 거래처: {code}"
    return replace(change, customer=code), ""


def _md(ymd: str) -> str:
    return md(ymd) if ymd else "—"


def cells(line: OrderLine) -> dict[str, Any]:
    """엑셀 주문장부 한 줄의 칸들(서버 칸 이름 → 값). 도우미 설정이 칸 이름을 열에 잇는다."""
    # `str(normalize())` 는 끝이 0 인 수를 지수 꼴(20 → 2E+1)로 적는다.
    qty = format(line.qty.normalize(), "f") if isinstance(line.qty, Decimal) else str(line.qty)
    return {
        "id": line.ref,
        "received_at": line.received_on.isoformat(),
        "at": line.at,
        "source": line.source,
        "by": line.by,
        "customer_code": line.customer_code,
        "customer_name": line.customer_name,
        "item_raw": line.item_raw,
        "code": line.code,
        "qty": qty,
        "unit": line.unit,
        "price": line.price,
        "delivery_date": line.delivery_on.isoformat() if line.delivery_on else "",
        "status": line.status,
        "check": line.asked,
        "note": line.note,
    }


def write_cells(line: OrderLine, sheet: dict[str, Any] | None) -> dict[str, Any]:
    """쓰기 일감에 실을 칸. 엑셀 사본에 있는 줄은 사본과 다른 칸만 — 손 편집한 칸을 덮지 않는다."""
    full = cells(line)
    if sheet is None:
        return full
    changed = {k: v for k, v in full.items() if k != "id" and norm(v) != norm(sheet.get(k))}
    if not full["delivery_date"]:
        changed.pop("delivery_date", None)  # 앱은 날짜를 지우지 않는다(#376)
    return changed


def write_lines(lines: Sequence[OrderLine]) -> list[dict[str, Any]]:
    """쓰기 일감의 줄들. 「있는 줄만」(`update_only`) 규칙은 여기 한 곳에서 정한다(#108·#109).

    사본에 있는 줄(다른 칸만 싣는다)이나 이미 엑셀에 한 번 쓴 줄은 「있는 줄만」 — 엑셀에서
    사라졌으면 덧붙이지 않고 불일치(`missing`)로 멈춘다. 한 번도 안 쓴 새 줄만 덧붙인다."""
    refs = [x.ref for x in lines]
    sheet = snapshots.values(services.SHEET, refs)
    done = writes.written(refs)
    out: list[dict[str, Any]] = []
    for line in lines:
        row = sheet.get(line.ref)
        item: dict[str, Any] = {"id": line.ref, "cells": write_cells(line, row)}
        if row is not None or line.ref in done:
            item["update_only"] = True
        out.append(item)
    return out


OK_LABEL = {
    "change": "원래 주문에 적용",
    "cancel": "원래 주문 취소",
    "inquiry": "주문 아님",
    "other": "주문 아님",
}


def _resent(flow: str, messages: Sequence[Message]) -> set[str]:
    """보낸 사람·원문이 모두 같은 확인 전 건이 또 있는 건(#403). 한 붙여넣기에서 나뉜 형제 건은
    세지 않고, 보낸 사람이 비면 같다고 보지 않는다."""
    waiting = [m for m in messages if m.state in Message.OPEN and m.draft.get("sender")]
    if not waiting:
        return set()
    seen: dict[tuple[str, str], set[str]] = {}
    others = Message.objects.filter(
        state__in=Message.OPEN,
        paste__flow=flow,
        draft__sender__in=[m.draft["sender"] for m in waiting],
    ).values_list("draft__sender", "text", "paste_id")
    for sender, text, paste in others:
        seen.setdefault((sender, text.strip()), set()).add(paste)
    return {
        m.pk
        for m in waiting  # 목록을 읽은 뒤 처리된 건은 위 조회에 없다
        if seen.get((m.draft["sender"], m.text.strip()), set()) - {m.paste_id}
    }


def _ai_items(card: flows.Card) -> dict[int, list[str]]:
    """카드의 줄마다 AI 품목 후보. 저장한 줄 번호(`at`)로 찾는다."""
    ai = card.message.ai
    hints = ai.get("lines", {}) if isinstance(ai, dict) else {}
    at = card.extra.get("at", {})
    lines = card.extra.get("shown", card.draft).lines
    return {i: hints.get(str(at.get(i, i)), {}).get("code", []) for i in range(len(lines))}


def _draft(card: flows.Card) -> Draft:
    d = card.draft
    return d if not isinstance(d, Mapping) else drafting.draft_from_dict(d)


def qty_text(qty: Number) -> str:
    return f"{qty:g}" if isinstance(qty, float) else str(qty)


LINK_KINDS = ("change", "cancel", "inquiry")


@dataclass(frozen=True)
class LinkPicker:
    """「기존 주문」 고르기 칸. 처리를 바꾸는 즉시 보이도록 다른 처리의 초안에도 후보를 둔다.

    거래처를 바꾸는 즉시 보이도록 장부의 모든 거래처 후보를 (거래처 코드, 후보) 로 싣고, 지금
    거래처(없으면 거래처 후보들 `pool`)의 것만 보인다.
    """

    shown: bool
    links: list[tuple[str, Link]]
    pool: list[str]
    selected: list[str]
    note: str  # 보이는 후보 위의 알림(말한 품목과 맞는 주문이 없음 등)
    empty: str  # 보이는 후보가 없을 때

    @property
    def rows(self) -> list[tuple[str, Link, bool]]:
        """(거래처 코드, 후보, 지금 보임)."""
        return [(code, link, code in self.pool) for code, link in self.links]

    @property
    def count(self) -> int:
        return sum(1 for code, _ in self.links if code in self.pool)


class LinkIndex:
    """확인할 건 한 번 그리는 동안의 장부: 거래처별로 한 번 묶고, 같은 (거래처, 처리, 말한 품목)
    후보는 초안이 몇이든 한 번만 만든다."""

    def __init__(self, ref: Reference, rows: Sequence[Row]) -> None:
        self.ref = ref
        self.by_code: dict[str, list[Row]] = {}
        for r in rows:
            for code in [r.customer_code] if r.customer_code else r.customer_cands:
                self.by_code.setdefault(code, []).append(r)
        self._probes: dict[tuple[str, str, tuple[str, ...]], tuple[list[Link], str]] = {}

    def probe(self, draft: Draft, code: str, kind: str) -> tuple[list[Link], str]:
        key = (code, kind, tuple(draft.mentioned_codes))
        if key not in self._probes:
            one = replace(
                draft,
                kind=kind,  # type: ignore[arg-type]
                customer=CustomerPick(code),
                selected_links=[],
                links=[],
            )
            probe = refresh_links(self.ref, one, self.by_code.get(code, []))
            self._probes[key] = (probe.links, probe.link_note)
        return self._probes[key]


def _link_picker(index: LinkIndex, draft: Draft, options: list[str]) -> LinkPicker:
    shown = draft.kind in LINK_KINDS
    kind = draft.kind if shown else "change"
    pool = [draft.customer.code] if draft.customer.code else list(options)
    codes = dict.fromkeys([*pool, *index.by_code])
    links: list[tuple[str, Link]] = []
    note = ""
    for code in codes:
        found, link_note = index.probe(draft, code, kind)
        links += [(code, link) for link in found]
        if code in pool and link_note and (found or link_note == LINK_MANUAL):
            note = link_note
    empty = "이 거래처의 장부 주문이 없음" if kind == "inquiry" else "연결할 미출고 주문이 없음"
    selected = draft.selected_links if shown else []
    return LinkPicker(shown, links, pool, selected, note, empty)


class OrderFlow(flows.Flow):
    key = "orders"
    label = "주문"
    icon = "order"
    kinds = KIND_LABEL
    fields = (
        flows.Field("customer", "거래처"),
        flows.Field("item", "품목"),
        flows.Field("qty", "수량"),
    )
    card_template = "orders/_card.html"
    noun = "주문"
    source_label = "받은 글"
    pipe = "받은 글 → 주문장부"
    ok_labels = OK_LABEL
    kind_tones = {"change": "warning", "cancel": "warning"}  # noqa: RUF012
    output = flows.Slot("orders:dispatch", "배차표")
    review = flows.Slot("orders:prices", "단가 확인 필요")
    directory = flows.Slot("orders:customers", "거래처")
    words = flows.Slot("orders:words", "단어지도")
    extra_writes = flows.Slot("orders:customer_writes", "거래처")
    extra_writes_scope = WRITE_SCOPE
    card_actions_template = "orders/_card_actions.html"
    sheets = ("customers", "products", services.SHEET)
    write_sheet = services.SHEET
    write_label = "주문장부"
    exports = True

    reading_state = Message.Reading.CASE

    def drafts(self, text: str, today: str) -> list[tuple[str, dict[str, Any]]]:
        """글은 여기서 읽지 않는다 — 원문 전체를 담은 빈 건 하나. 읽기는 일감이 한다."""
        blank = drafting.Draft(original=text, text=text, date=today)
        return [(text, drafting.draft_to_dict(blank))]

    def queue_read(self, paste: Paste, principal: Principal) -> bool:
        intake_read.queue(paste, principal)
        return True

    def loose(self, paste: Paste) -> list[str]:
        messages = list(paste.messages.all())
        if any(m.reading in Message.BUSY for m in messages):
            return []
        drafts = [drafting.draft_from_dict(m.draft) for m in messages if m.draft.get("span")]
        return [u.text for u in loose_lines(paste.text, drafts)] if drafts else []

    def missed(self, paste: Paste) -> list[str]:
        messages = list(paste.messages.all())
        if any(m.reading in Message.BUSY for m in messages):
            return []
        drafts = [drafting.draft_from_dict(m.draft) for m in messages if m.draft.get("span")]
        if not drafts:
            return []
        customers_, products = context.master()
        known = Known(customers_, products, nicknames=context.customer_nicknames())
        return [u.text for u in missed_lines(paste.text, drafts, known)]

    def page_context(self) -> dict[str, Any]:
        return {"ref": reference.current()}

    def cards(self, messages: Sequence[Message], failed: flows.Card | None) -> list[flows.Card]:
        ref, rows = reference.current(), services.draft_ledger()
        by_id = {r.id: r for r in rows}
        index = LinkIndex(ref, rows)
        picks = dispatch.picks()
        resent = _resent(self.key, messages)
        panels = customers.panels([m.pk for m in messages])
        out: list[flows.Card] = []
        for message in messages:
            if failed and failed.message.pk == message.pk:
                card = failed
            else:
                card = flows.Card(message, services.current_draft(message, ref, rows))
            draft: Draft = card.draft
            card.extra["ref"] = ref
            # 읽은 건은 거래처를 고르면 화면이 바로 다시 읽기로 보낸다
            card.extra["reread"] = bool(
                services.fresh(draft)
                and message.read_from
                and message.reading == Message.Reading.DONE
                and draft.kind != "other"
            )
            if panel := panels.get(message.pk):
                card.extra["customer"] = panel
                card.extra["panel"] = "orders/_customer.html"
                # 막힌 화면은 방금 낸 고름(`failed_card`)이 먼저다
                card.extra.setdefault("picks", panel.held(message.draft.get("picks") or {}))
            shown: Draft = card.extra.setdefault("shown", draft)  # 막힌 화면은 뺀 줄도 그린다
            card.extra["line_miss"] = {
                i: {f.split(".", 1)[1] for f in card.missing if f.startswith(f"line{i}.")}
                for i in range(len(shown.lines))
            }
            card.extra.setdefault("auto", message.draft.get("auto") or {})
            options = [*(card.message.ai or {}).get("customer", []), *draft.customer.candidates]
            card.extra["customer_options"] = list(dict.fromkeys(options))
            card.extra["picker"] = _link_picker(index, draft, card.extra["customer_options"])
            card.extra["duplicates"] = {
                d.line: d.rows for d in suspect_duplicates(ref, shown, rows, _ai_items(card))
            }
            card.extra["resent"] = message.pk in resent
            if draft.kind == "inquiry":
                card.extra["answers"] = [
                    Answer(
                        link.summary,
                        _md(by_id[link.id].delivery_date),
                        dispatch.round_of(by_id[link.id], picks) or "—",
                    )
                    for link in draft.links
                    if link.id in by_id
                ]
            out.append(card)
        return out

    def failed_card(self, message: Message, post: QueryDict, error: flows.Missing) -> flows.Card:
        change, why = with_pick(card_edits(message, post), post)
        draft = services.apply_edits(services.current_draft(message), change)
        # 「뺀 줄」은 비고 칸에 안 넣고 뺀 줄 밑에 보인다 — 빼기를 풀면 같이 사라진다(#432)
        draft.note = change.note
        # 뺀 줄도 고치던 값 그대로 「빼기」를 고른 채 그린다 — 풀면 바로 되살아난다(#465)
        every = _every_line(post) if change.lines_posted else []
        kept = {line.at for line in change.lines}
        left = [i for i, line in enumerate(every) if line.at in kept]
        missing = [_on_screen(m, left) for m in error.missing]
        card = flows.Card(
            message,
            draft,
            errors=[m["msg"] for m in missing if not m["field"].endswith(".dup")],
            dups=[m["msg"] for m in missing if m["field"].endswith(".dup")],
            missing={m["field"] for m in missing},
        )
        if flows.SEEN_MISSED in card.missing:
            why = "남은 줄을 확인해 주세요."
        card.extra.update(why=why, picks=panel_picks(post))
        if change.lines_posted:
            shown = services.apply_edits(
                services.current_draft(message), replace(change, lines=every, dropped=())
            )
            card.extra["shown"] = shown
            card.extra["at"] = {i: line.at for i, line in enumerate(every)}
            card.extra["auto"] = _auto_units(every)
            card.extra["cut"] = {
                i: confirming.dropped_part(draft.lines, shown.lines[i])
                for i in range(len(every))
                if i not in left
            }
        return card

    def confirm(self, message: Message, post: QueryDict, by: AbstractBaseUser) -> flows.Confirmed:
        # 새 초안은 화면에 그린 판을 실어 와야 한다 — 표시를 못 본 확인은 새 내용을 보인다
        if "questions" in message.draft and not post.get("draft-version"):
            raise flows.Stale
        change, why = with_pick(card_edits(message, post), post)
        if why:
            raise flows.Missing([{"field": "customer", "msg": "거래처"}])
        try:
            return services.confirm(message, change, by, pending=_pending(message))
        except confirming.MissingFields as e:
            raise flows.Missing([{"field": m["field"], "msg": m["msg"]} for m in e.missing]) from e

    def confirm_form(self, message: Message) -> QueryDict:
        """화면이 미리 채워 보내는 값 그대로: 거래처·줄·배송일·메모·고른 주문(AI 후보는 빼고)."""
        draft = services.current_draft(message)
        form = QueryDict(mutable=True)
        form.update(
            {
                "kind": draft.kind,
                "customer": draft.customer.code or "",
                "lines": str(len(draft.lines)),
                "delivery_date": draft.delivery_date,
                "note": draft.note,
            }
        )
        form.setlist("link", list(draft.selected_links))
        for ask in draft.asks or ():
            if ask.answer:
                form[f"ask-{ask.kind}"] = ask.answer
        new = services.fresh(draft)
        if new and not drafting.screen_marks(new):
            form["draft-version"] = flows.version(message)
        for i, line in enumerate(draft.lines):
            form[f"code-{i}"] = line.code or ""
            form[f"qty-{i}"] = "" if line.qty is None else qty_text(line.qty)
            form[f"unit-{i}"] = line.unit or ""
            form.setlist(f"dup-{i}", list(line.dup_ok))
        return form

    def missing(self, message: Message) -> list[dict[str, str]]:
        """카드를 안 보고 확인할 때(Slack)의 빈 칸 — 아무것도 저장하지 않는다.

        `confirm` 이 낼 것(장부 중복 포함)에, 「품목일 수 있음」 알림이 있는 주문은 카드에서
        확인하게 그 알림을 더한다(#428)."""
        draft = services.apply_edits(
            services.current_draft(message), edits(self.confirm_form(message))
        )
        ref, draft = services.with_pending(reference.current(), draft, _pending(message))
        found = confirming.validate(ref, draft, services.draft_ledger())
        miss = [{"field": m["field"], "msg": m["msg"]} for m in found]
        if draft.kind in ("order", "change"):
            miss += [
                {"field": "lines", "msg": w} for w in draft.warnings if w.startswith(MAYBE_ITEM)
            ]
        if self.screen_marks(message):
            miss.append({"field": flows.SCREEN, "msg": "화면에서 확인"})
        panel = customers.panels([message.pk]).get(message.pk)
        picked = panel and panel.held(message.draft.get("picks") or {})
        if picked and not any(m["field"] == "customer" for m in miss):
            miss.append({"field": "customer", "msg": "고른 거래처 확인 전"})
        return miss

    def notices(self, message: Message) -> list[flows.Alert]:
        draft = services.fresh(drafting.draft_from_dict(message.draft or {}))
        if draft is None:
            return []
        said = (
            ("photo", "사진이 있습니다.", "사진은 읽지 않았습니다"),
            ("more", "추가 주문이 있다고 합니다.", "이 건에는 들어 있지 않습니다"),
        )
        out = []
        for name, title, body in said:
            if getattr(draft, name):
                quotes = [f"「{s.quote}」" for s in draft.evidence.get(name, []) if s.quote]
                out.append(flows.Alert(title, " ".join([*quotes, body]), "warning"))
        return out

    def screen_marks(self, message: Message) -> list[str]:
        new = services.fresh(drafting.draft_from_dict(message.draft))
        marks = drafting.screen_marks(new) if new else []
        if self.missed(message.paste):
            marks.append(drafting.MISSED_LABEL)
        return marks

    def headline(self, message: Message) -> str:
        """「보낸 사람 · 본문」 — 원문의 날짜 줄·[이름] [시각] 머리는 뺀다."""
        draft = message.draft or {}
        body = str(draft.get("text") or "").replace("\n", " ") or message.text
        sender = str(draft.get("sender") or "")
        return f"{sender} · {body}" if sender else body

    def rework(
        self, message: Message, post: QueryDict, action: str, principal: Principal | None = None
    ) -> bool:
        """지금 고친 값(뺀 줄 포함)을 초안에 남긴다. 「줄 더하기」(`add_line`)면
        빈 줄 하나를 더하고, 거래처 단추(`keep`)는 남기기만 한다. 거래처를 고른 것(`reread`,
        `add_line` 때 바뀐 거래처도)은 남긴 뒤 그 거래처로 품목을 다시 읽는다."""
        if action not in ("add_line", "keep", "reread"):
            return False
        change = card_edits(message, post)
        current = services.current_draft(message)
        before = current.customer.code
        draft = services.apply_edits(current, change)
        if action == "add_line" and len(draft.lines) < MAX_LINES:
            line = drafting.Line()
            if services.fresh(draft):
                line.fixed = ["added"]
            draft.lines.append(line)
        again: tuple[str, ...] = ()
        new = services.fresh(draft)
        # `keep` 뒤에는 거래처 맞추기(`customers.release`)가 잇는다
        if action != "keep" and new and new.customer.code != before:
            reread.forget(new, before)
            if principal:
                again = intake_read.queue_again(message, new, principal)
        hints = message.ai.get("lines") if isinstance(message.ai, dict) else None
        if (
            isinstance(hints, dict) and change.lines_posted
        ):  # AI 후보(줄 번호 열쇠)도 남은 줄을 따라간다
            moved = {
                str(new): hints[str(e.at)]
                for new, e in enumerate(change.lines)
                if str(e.at) in hints
            }
            if moved:
                message.ai["lines"] = moved
            else:
                message.ai.pop("lines")
        # 패널에서 고르던 곳은 건의 거래처로 삼지 않고 다시 그릴 값으로만 둔다(#432)
        message.draft = drafting.draft_to_dict(draft)
        if picks := panel_picks(post):
            message.draft["picks"] = picks
        if auto := _auto_units(change.lines):
            message.draft["auto"] = auto
        flows.save_draft(message, ["ai", *again])
        return True

    def versioned(self, draft: Mapping[str, Any]) -> Any:
        """사람이 고치는 칸만. 거래처와 거기서 나오는 것(후보·지난 주문)은 뺀다(#385)."""
        lines = [
            [line.get(k) for k in ("code", "qty", "unit", "dup_ok")]
            for line in draft.get("lines", [])
        ]
        shape = [draft.get("kind"), lines, draft.get("delivery_date"), draft.get("note")]
        # 물음이 있을 때만 더한다 — 늘 더하면 배포 때 열려 있던 카드가 모두 「바뀌었음」이 된다
        if asked := [[a.get("kind"), a.get("answer")] for a in draft.get("asks") or ()]:
            shape.append(asked)
        seen = [
            draft.get("marks") or {},
            [line.get("marks") or {} for line in draft.get("lines", [])],
            draft.get("questions") or [],
            draft.get("unused") or [],
        ]
        if "questions" in draft:  # 새 초안은 표시까지가 판이다
            shape.append(seen)
        return shape

    def customer_code(self, draft: Mapping[str, Any]) -> str:
        picked = draft.get("customer") or {}
        return str(picked.get("code") or "")[:32]  # 폼이 보낸 값이라 칸 길이를 넘을 수 있다

    def customer_named(self, name: str) -> str:
        codes = list(Customer.objects.filter(name=name).values_list("code", flat=True)[:2])
        return codes[0] if len(codes) == 1 else ""

    def customer_url(self, code: str) -> str:
        kwargs = {"slug": current_tenant().slug, "code": code}
        return reverse("orders:customer_detail", kwargs=kwargs)

    def on_ready(self, message: Message) -> None:
        customers.consider(message)

    def on_confirm(self, message: Message, by: AbstractBaseUser) -> None:
        customers.confirmed(message, by)

    def on_skip(self, message: Message, by: AbstractBaseUser) -> None:
        customers.skipped(message, by)

    def on_restore(self, message: Message) -> None:
        customers.restored(message)

    def lock_confirm(self, message_id: str) -> None:
        customers.lock(message_id)

    def write_held(self, message: Message) -> bool:
        """거래처 대기: 거래처 코드 없이 확인한 줄은 거래처가 장부에 반영된 뒤에 쓴다."""
        return (
            customers.waiting(message.pk) is not None
            and OrderLine.objects.filter(message=message, customer_code="").exists()
        )

    def held_count(self) -> int:
        waiting = ProposalMessage.objects.filter(proposal__state__in=customers.WAITING)
        held = OrderLine.objects.filter(
            customer_code="", message_id__in=waiting.values("message_id")
        )
        return held.values("message_id").order_by().distinct().count()

    def card_context(self, request: HttpRequest, card: flows.Card) -> dict[str, Any]:
        # 링크는 화면에서 고른 값이 아니라 저장된 거래처 코드의 것. 사본에 없는 코드는 이름이 없다.
        code = card.message.customer_code
        linked = card.extra["ref"].customer(code) if code else None
        link = {"customer_link": linked} if linked and shell.can(request, "intake.paste") else {}
        panel: customers.Panel | None = card.extra.get("customer")
        if panel is None:
            return link
        form: customers.Form = getattr(request, "ax_customer", None) or customers.Form()
        lost = customers.missed_by_discard(panel.proposal) if panel.drafting else []
        return link | {
            "discard_missed": lost,
            "discard_seen": flows.digest(lost),
            "can_write": shell.can(request, WRITE_SCOPE),
            "has_helper": customers.has_helper(),
            "unmapped": customers.unmapped_fields(),
            "cf": form,
            "fields": {
                "name": panel.name,
                "code": "",
                "phone": "",
                "address": "",
                **panel.proposal.draft,
                **form.posted,
            },
        }

    def write_rows(self, ids: Sequence[str]) -> list[dict[str, Any]]:
        return write_lines(list(OrderLine.objects.filter(ref__in=list(ids)).order_by("ref")))

    def export(self, ids: Sequence[str]) -> bytes:
        from orders import export  # export·prices 가 이 모듈을 부른다

        return export.build(ids, self._closable_prices())

    def unpriced(self, ids: Sequence[str]) -> int:
        from orders import export

        return export.unpriced(ids, self._closable_prices())

    def _closable_prices(self) -> dict[str, int]:
        from orders import prices

        closable = [j for j in prices.pending_jobs() if j.status != Job.Status.WRITING]
        return prices.sending(closable)

    def loose_writes(self) -> list[flows.LooseWrite]:
        from orders import prices

        out = []
        today = timezone.localdate(now())
        shown = [*prices.pending_jobs(), *prices.closed_by_hand(today)]
        what = prices.shown_whats(shown)
        for job in shown:
            label = " · ".join(
                f"{what.get(x['id']) or '엑셀 줄'} 단가 {int(x['cells']['price']):,}"
                for x in job.payload.get("lines", [])
            )
            writing, closed = job.status == Job.Status.WRITING, job.status == Job.Status.CLOSED
            out.append(flows.LooseWrite(job.pk, label, writing, closed))
        return out

    def row_problem(self, sheet: str, key: str, values: Mapping[str, Any]) -> str:
        return reference.row_problem(sheet, key, values)

    def on_snapshot(self, sheet: str, rows: list[dict[str, Any]]) -> None:
        if sheet in ("customers", "products"):
            reference.replace_part(sheet, rows)
        if sheet == "customers":  # 기다리던 새 거래처 줄이 보이는가
            ledger_writes.on_copy()

    def extra_writes_count(self) -> int:
        return CustomerProposal.objects.filter(state__in=customers.WAITING).count()

    def review_count(self) -> int:
        return sum(1 for r in services.ledger_rows() if needs_price(r))

    def title(self, card: flows.Card) -> str:
        """정해진 거래처, 정해지기 전은 거래처 후보(파서·AI) 첫째의 이름, 없으면 보낸 사람."""
        return self.customer(card) or super().title(card)

    def customer(self, card: flows.Card) -> str:
        draft = _draft(card)
        ai = (
            (card.message.ai or {}).get("customer", []) if isinstance(card.message.ai, dict) else []
        )
        code = draft.customer.code or next(iter([*draft.customer.candidates, *ai]), None)
        if code:
            ref: Reference = card.extra.get("ref") or card.extra.setdefault(
                "ref", reference.current()
            )
            found = ref.customer(code)
            if found is not None:
                # 고르기 전에 동명의 구분 값·전화를 붙이면 정해진 것처럼 읽힌다(#302).
                chosen = draft.customer.code
                return short_customer_label(ref, found) if chosen else found.name
        return ""

    def delivery(self, card: flows.Card) -> str | None:
        draft = _draft(card)
        if draft.kind == "inquiry":
            return None
        if services.fresh(draft) and "→" in draft.date_flag:
            return draft.date_flag  # 풀어 쓴 날은 인용과 나란히 보인다
        return md(draft.delivery_date)

    def summary(self, card: flows.Card) -> str:
        return " · ".join(self.items(card)) or self.kinds.get(_draft(card).kind, "")

    def items(self, card: flows.Card) -> list[str]:
        draft = _draft(card)
        if draft.kind == "inquiry":
            return ["배송 문의"]
        ref = card.extra.get("ref") or reference.current()
        parts = []
        for line in draft.lines:
            product = ref.product(line.code)
            name = product.name if product else line.raw
            # 품목 미정이면 이름 자리가 원문 조각이라 수량이 이미 들어 있을 수 있다.
            said = not product and line.qty_raw is not None and qty_text(line.qty_raw) in line.raw
            qty = ""
            if line.qty is not None and not said:
                qty = f" {qty_text(line.qty)}{line.unit or ''}"
                if (times := draft.times(line)) > 1:
                    qty += f" × {times}곳"
            part = f"{name}{qty}"
            # 원문 한 문장에서 나온 품목 미정 줄들은 같은 문구 — 요약엔 한 번만(#162).
            if not product and part in parts:
                continue
            parts.append(part)
        return parts

    def flags(self, card: flows.Card) -> list[flows.Flag]:
        draft = _draft(card)
        out = []
        if len(draft.customer.candidates) > 1:
            out.append(flows.Flag("동명 거래처", "warning"))
        if card.message.ai:
            out.append(flows.Flag("AI 후보", "ai"))
        resent = card.extra.get("resent")
        if draft.dup_warn or resent or any(card.extra.get("duplicates", {}).values()):
            out.append(flows.Flag("중복 의심", "danger"))
        if any(line.conversion for line in draft.lines):
            out.append(flows.Flag("환산", "info"))
        if draft.handoffs:
            out.append(flows.Flag("넘길 일", "info"))
        return out

    def alerts(self, card: flows.Card) -> list[flows.Alert]:
        draft = _draft(card)
        out = [flows.Alert("중복 등록 의심.", w, "danger") for w in draft.dup_warn]
        if card.extra.get("resent"):
            out.append(flows.Alert("중복 의심.", "같은 글이 확인 전에 또 있습니다", "warning"))
        out += self.notices(card.message)
        out += [
            flows.Alert("확인하세요.", w, "warning", at_ok=w.startswith(MAYBE_ITEM))
            for w in draft.warnings
        ]
        return out

    def evidence(self, card: flows.Card) -> list[str]:
        draft = _draft(card)
        out = [line.raw for line in draft.lines if line.raw]
        if new := services.fresh(draft):
            found = [*new.evidence.values()]
            found += [sources for line in new.lines for sources in line.evidence.values()]
            out += [s.quote for sources in found for s in sources if s.quote]
        return list(dict.fromkeys(out))
