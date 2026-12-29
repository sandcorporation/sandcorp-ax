"""「쓰기 상태」의 거래처 갈래(명세 #215 3절): 끝나지 않은 거래처 쓰기와 묶인 주문, 오늘 반영된 것.

단추가 부르는 일은 `ledger_writes` 와 `customers.discard` 뿐이다. 코드를 받는 동작과 버리기는
주소의 `?act=&p=` 로 그 줄에 칸·확인 상자를 편다.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass

from django.contrib.auth.base_user import AbstractBaseUser
from django.db.models import Q
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect, QueryDict
from django.shortcuts import get_object_or_404, render
from django.utils import timezone
from sandcorp_kit.core.clock import now

from accounts.access import member_page
from accounts.notices import notify
from connector import mapping
from connector.models import Job, Write
from intake import flows, shell
from intake.models import Message
from orders import customers, ledger_writes, reference
from orders.models import OrderLine
from proposals.models import CustomerProposal, ProposalMessage
from proposals.services import SHEET, WRITE_SCOPE
from proposals.transitions import (
    EXISTS,
    NOT_SEEN,
    STOP_LABELS,
    TWO_ROWS,
    Refusal,
    Rejected,
    State,
)

# 줄 차례(사람 손이 필요한 것부터)와 배지 색
TONES = {
    State.STOPPED: "danger",
    State.WRITING: "info",
    State.AWAITING_COPY: "warning",
    State.DRAFT: "neutral",
    State.APPLIED: "success",
}
TODAY = (
    "오늘 반영됨"  # 이 화면의 반영됨은 오늘 끝난 것만 — 「거래처 N」 탭 수(끝나지 않은 것)와 다르다
)
# 확인한 주문의 장부 쓰기 상태 → 묶인 주문 글
SENT = {
    Write.Status.WAITING: "나감",
    Write.Status.DONE: "완료",
    Write.Status.FAILED: "실패",
    Write.Status.MISMATCH: "불일치",
    Write.Status.MANUAL: "직접 넣음",
    Write.Status.SENDING: "보내는 중",
    Write.Status.SENT: "보냄",
    Write.Status.BOUNCED: "반송",
    Write.Status.COMPLAINED: "수신 거부",
    Write.Status.UNKNOWN: "알 수 없음",
}


@dataclass(frozen=True)
class CodeForm:
    """코드를 받는 동작: 단추 글, 코드 칸 이름."""

    label: str
    field: str


CODE_FORMS = {
    "write": CodeForm("장부에 쓰기", "거래처 코드"),
    "later": CodeForm("등록 뒤 다시 맞추기", "장부에 넣을 코드"),
    "manual": CodeForm("직접 넣음", "장부에 넣은 코드"),
    "fix": CodeForm("코드 고치기", "새 코드"),
}
# 동작 → 끝난 뒤 알림의 말
DONE = {
    "resend": "다시 보냄",
    "write": "장부에 쓰기",
    "later": "등록 뒤 다시 맞추기",
    "manual": "직접 넣음",
    "fix": "코드 고침",
    "discard": "버림",
}


@dataclass(frozen=True)
class Order:
    label: str
    url: str
    state: str  # 이 주문이 장부로 가는 길의 어디에 있나


@dataclass(frozen=True)
class Button:
    act: str
    label: str
    spot: str  # 그만둔 뒤 초점이 돌아올 이름


@dataclass(frozen=True)
class Row:
    id: str
    name: str
    code: str
    state: State
    reason: str  # 줄 이름에 붙는 멈춤 까닭
    why: str
    note: str
    orders: list[Order]
    buttons: list[Button]
    writing: bool  # 도우미가 엑셀에 쓰는 중이라 버릴 수 없다
    draft: Mapping[str, object]  # 등록 초안 칸. 보관 기한이 지나면 전화·주소가 없다

    @property
    def by_hand(self) -> bool:
        """사람이 장부에 직접 적어야 할 수 있는 줄."""
        return self.state in (State.AWAITING_COPY, State.STOPPED)

    @property
    def title(self) -> str:
        status = f"{self.state.label}: {self.reason}" if self.reason else self.state.label
        return f"{self.name} 거래처 쓰기, {status}"

    @property
    def tone(self) -> str:
        return TONES[self.state]

    @property
    def orders_state(self) -> str:
        """묶인 주문의 상태. 모두 같으면 그 글, 섞이면 「나감 1 · 확인 전 1」."""
        found = Counter(o.state for o in self.orders)
        if len(found) == 1:
            return next(iter(found))
        return " · ".join(f"{word} {n}" for word, n in found.items())

    @property
    def open(self) -> bool:
        return self.state is not State.APPLIED

    @property
    def discard_spot(self) -> str:
        return f"{self.id}-discard"


@dataclass(frozen=True)
class Opened:
    """줄에 편 칸·확인 상자, 거절 글."""

    act: str = ""
    proposal: str = ""
    code: str = ""
    error: str = ""  # 코드 칸 아래
    head: str = ""  # 화면 위

    @property
    def form(self) -> CodeForm | None:
        return CODE_FORMS.get(self.act)


def _acts(state: State, stop_reason: str, has_helper: bool) -> list[str]:
    if state is State.DRAFT:
        return ["write", "later"] if has_helper else ["later"]
    if state is State.STOPPED:
        # 장부에 그 코드 줄이 있으면 다시 보내지 않는다(전이가 거절한다).
        return ["manual"] if stop_reason in (EXISTS, TWO_ROWS) else ["resend", "manual"]
    if state is State.AWAITING_COPY:
        return ["fix"]
    return []


def _why(proposal: CustomerProposal, writing: bool) -> str:
    if writing:
        return "도우미가 쓰는 중 · 끝나기 전에는 버릴 수 없음"
    if proposal.state != State.STOPPED:
        return ""
    code = proposal.waiting_code
    return {
        EXISTS: f"장부에 {code} 줄이 이미 있습니다. 「직접 넣음」에 코드를 적으세요.",
        TWO_ROWS: f"장부에 {code} 줄이 두 개 이상입니다. 「직접 넣음」에 코드를 적으세요.",
        NOT_SEEN: f"시한이 지나도록 장부에 {code} 줄이 보이지 않았습니다.",
    }.get(proposal.stop_reason, proposal.stop_reason)


def _note(proposal: CustomerProposal, writing: bool, helper_on: bool) -> str:
    if proposal.state == State.AWAITING_COPY and proposal.deadline:
        due = timezone.localtime(proposal.deadline)
        return f"시한 {due.month}/{due.day} {due:%H:%M}"
    if proposal.state == State.WRITING and not writing:
        return "일감 대기" if helper_on else "일감 대기 · 도우미 꺼짐"
    return ""


def _bound(proposals: Sequence[CustomerProposal]) -> dict[str, list[Message]]:
    """제안마다 묶인 주문. 끝나지 않은 제안은 버리면 함께 버려지는 것(확인 전이거나 장부 쓰기를
    미뤄 둔 건)만, 반영된 제안은 버리지 않은 것 전부."""
    links = list(
        ProposalMessage.objects.filter(proposal__in=proposals)
        .select_related("message__paste")
        .order_by("message__paste__pasted_at", "message__position")
    )
    held = set(
        OrderLine.objects.filter(
            message_id__in=[x.message_id for x in links], customer_code=""
        ).values_list("message_id", flat=True)
    )
    applied = {p.pk for p in proposals if p.state == State.APPLIED}
    out: dict[str, list[Message]] = {p.pk: [] for p in proposals}
    for link in links:
        message = link.message
        if link.proposal_id in applied:
            counts = message.state != Message.State.SKIPPED
        else:
            counts = message.state in Message.OPEN or message.pk in held
        if counts:
            out[link.proposal_id].append(message)
    return out


def _order_state(message: Message, proposal: State, written: str | None) -> str:
    """주문 하나의 글. 거래처가 반영됐어도 확인 전이면 장부에 안 갔다."""
    if message.state in Message.OPEN:
        return "확인 전"
    if proposal is State.STOPPED:
        return "보류"
    if proposal is not State.APPLIED:
        return "거래처 대기"
    return SENT[Write.Status(written)] if written else "확인됨"  # 쓸 것 없이 끝난 건


def rows() -> list[Row]:
    today = timezone.localdate(now())
    found = list(
        CustomerProposal.objects.filter(
            Q(state__in=customers.WAITING) | Q(state=State.APPLIED, updated_at__date=today)
        )
        .select_related("job")
        .order_by("-updated_at")
    )
    order = list(TONES)
    found.sort(key=lambda p: order.index(State(p.state)))
    bound = _bound(found)
    written = dict(
        Write.objects.filter(
            message_id__in=[m.pk for messages in bound.values() for m in messages]
        ).values_list("message_id", "status")
    )
    ref = reference.current()
    has_helper, helper_on = customers.has_helper(), shell.helper_state().on

    def linked(message: Message, proposal: State) -> Order:
        flow = flows.of(message)
        card = flows.Card(message, message.draft, extra={"ref": ref})
        label = f"{message.position + 1}번 {flow.title(card)} · {flow.summary(card)}"
        state = _order_state(message, proposal, written.get(message.pk))
        return Order(label, shell.case_url(message, flow), state)

    out = []
    for p in found:
        state = State(p.state)
        # 대기·집힘 일감만 닫을 수 있다(`proposals.services` 와 같은 법).
        writing = (
            state is State.WRITING
            and p.job is not None
            and p.job.status not in (Job.Status.OPEN, Job.Status.LEASED)
        )
        buttons = [
            Button(
                act, CODE_FORMS[act].label if act in CODE_FORMS else "다시 보내기", f"{p.pk}-{act}"
            )
            for act in _acts(state, p.stop_reason, has_helper)
        ]
        out.append(
            Row(
                id=p.pk,
                name=customers.name_of(p),
                code=p.waiting_code or str(p.draft.get("code") or ""),
                state=state,
                reason=STOP_LABELS.get(p.stop_reason, p.stop_reason),
                why=_why(p, writing),
                note=_note(p, writing, helper_on),
                orders=[linked(m, state) for m in bound[p.pk]],
                buttons=buttons,
                writing=writing,
                draft=p.draft,
            )
        )
    return out


def _count(found: Sequence[Row], state: State) -> int:
    return sum(1 for r in found if r.state is state)


def _missed(opened: Opened, found: Sequence[Row]) -> dict[str, object]:
    """버리기 확인 상자에 보일, 이 버리기로 끝나는 묶음의 남은 줄(#460)."""
    if opened.act != "discard" or opened.proposal not in {r.id for r in found}:
        return {}
    lines = customers.missed_by_discard(CustomerProposal.objects.get(pk=opened.proposal))
    return {"missed": lines, "missed_seen": flows.digest(lines)}


def _page(request: HttpRequest, opened: Opened, status: int = 200) -> HttpResponse:
    found = rows()
    if opened.form and not opened.error and not opened.code and opened.act in ("write", "later"):
        draft = next((r.code for r in found if r.id == opened.proposal), "")
        opened = Opened(opened.act, opened.proposal, code=draft)
    mapped = mapping.sheets().get(SHEET)
    context = shell.context(request, "writes") | {
        "rows": found,
        "stats": [
            (TODAY if state is State.APPLIED else state.label, tone, _count(found, state))
            for state, tone in TONES.items()
        ],
        "opened": opened,
        "unmapped": customers.unmapped_fields(),
        "back": request.GET.get("back", ""),
        "sheet": mapped["tab"] if mapped else "거래처",
        "writes_tabs": shell.writes_tabs(request, shell.flow_of(request), extra=True),
        **_missed(opened, found),
    }
    return render(request, "orders/customer_writes.html", context, status=status)


def _run(
    act: str,
    proposal_id: str,
    post: QueryDict,
    *,
    by: AbstractBaseUser,
    scopes: Collection[str],
) -> Rejected | None:
    code = post.get("code", "").strip()[:64]
    if act == "resend":
        return ledger_writes.resend(proposal_id, by=by, scopes=scopes)
    if act == "write":
        return ledger_writes.write(proposal_id, {"code": code}, by=by, scopes=scopes)
    if act == "later":
        return ledger_writes.register_later(proposal_id, {"code": code}, by=by, scopes=scopes)
    if act == "manual":
        return ledger_writes.manual(proposal_id, code, by=by, scopes=scopes)
    if act == "fix":
        return ledger_writes.fix_code(proposal_id, code, by=by, scopes=scopes)
    return customers.discard(proposal_id, by=by, scopes=scopes, post=post)


@member_page(WRITE_SCOPE)
def customer_writes(request: HttpRequest, slug: str) -> HttpResponse:
    request.ax_flow = flows.find("orders")  # type: ignore[attr-defined]
    if request.method != "POST":
        opened = Opened(request.GET.get("act", ""), request.GET.get("p", ""))
        return _page(request, opened)
    assert request.user.is_authenticated
    act = request.POST.get("action", "")
    if act not in DONE:
        return HttpResponse(status=400)
    proposal = get_object_or_404(CustomerProposal, pk=request.POST.get("proposal", ""))
    code = request.POST.get("code", "").strip()[:64]
    name = customers.name_of(proposal)
    dropped = len(_bound([proposal])[proposal.pk]) if act == "discard" else 0
    if act == "write" and not customers.has_helper():
        return _page(request, Opened(head="도우미 없음"), 409)
    try:
        result = _run(act, proposal.pk, request.POST, by=request.user, scopes=[WRITE_SCOPE])
    except flows.Missing:
        unseen = Opened(act, proposal.pk, error="남은 줄을 확인해 주세요.")
        return _page(request, unseen, 400)
    if result and result.refusal in (Refusal.CODE_REQUIRED, Refusal.DUPLICATE_CODE):
        status = 400 if result.refusal == Refusal.CODE_REQUIRED else 409
        return _page(request, Opened(act, proposal.pk, code, error=result.reason), status)
    if result and result.refusal != Refusal.ALREADY:
        status = 403 if result.refusal == Refusal.FORBIDDEN else 409
        return _page(request, Opened(head=f"{name} · {result.reason}"), status)
    if result:  # 먼저 누른 사람이 있다
        text = f"{name} · {result.reason}"
    elif act == "discard":
        text = f"{name} 버림 · 묶인 주문 {dropped}건 버림"
    else:
        proposal.refresh_from_db()
        text = f"{name} {DONE[act]} · {State(proposal.state).label}"
    notify(request, text, focus=proposal.pk)
    return HttpResponseRedirect(request.path, status=303)
