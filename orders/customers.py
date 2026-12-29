"""주문 ↔ 새 거래처 제안(명세 #215 5·6절).

받은 주문의 거래처를 모르면 제안을 만들거나 열린 제안에 묶고, 사람의 판단(같음·새 거래처·등록
초안)을 전이(`proposals.services.apply`)한 뒤 묶인 주문을 따라가게 한다. 갈래는 `orders.judge`.

묶인 주문이 확인될 때 제안이 아직 반영 전(`WAITING`)이면 확인 줄만 남기고 장부 쓰기는 미룬다.
거래처 코드가 정해지면 `release` 가 확인한 줄에 코드를 채우고 그때 쓴다. 거래처를 장부에 넣고
반영을 기다리는 일은 `orders.ledger_writes`.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import asdict, dataclass, field

from django.contrib.auth.base_user import AbstractBaseUser
from django.db import connection, transaction
from django.db.models import QuerySet
from django.http import QueryDict
from django.utils import timezone
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import current_tenant
from sandcorp_kit.core.principal import Principal

from accounts import korean
from connector import mapping, snapshots
from connector.models import Helper
from intake import flows, writes
from intake import services as intake_services
from intake.card_hooks import card_changed
from intake.models import Handoff, Message
from orders import confirming, intake_read, judge, reference, reread, services, wordmap
from orders import draft as drafting
from orders.draft import Draft
from orders.models import Customer, OrderLine
from proposals import services as proposals
from proposals.models import CustomerProposal, ProposalMessage
from proposals.transitions import OPEN, Event, Rejected, State

# 거래처가 장부에 반영되기 전 — 묶인 주문은 확인할 수 있지만 장부 쓰기는 미룬다.
WAITING = (State.DRAFT, State.WRITING, State.AWAITING_COPY, State.STOPPED)


def of(message_id: str) -> CustomerProposal | None:
    link = ProposalMessage.objects.filter(message_id=message_id).select_related("proposal").first()
    return link.proposal if link else None


def waiting(message_id: str) -> CustomerProposal | None:
    proposal = of(message_id)
    return proposal if proposal and proposal.state in WAITING else None


def lock(message_id: str) -> None:
    """확인 전에 그 건의 제안을 잠근다. 판단 쪽과 같은 차례(제안 → 건)라 서로 기다리지 않고,
    확인과 「같음」이 겹쳐도 장부 쓰기가 빠지지 않는다."""
    ids = ProposalMessage.objects.filter(message_id=message_id).values("proposal_id")
    list(CustomerProposal.objects.select_for_update().filter(pk__in=ids))


def name_of(proposal: CustomerProposal) -> str:
    return str(proposal.draft.get("name") or proposal.name_key)


# ── 제안 만들기 ──────────────────────────────────────────────────────────────────────────


def _party(message: Message, draft: Draft) -> tuple[judge.Party, list[str]]:
    """AI 가 뽑은 칸(새 초안은 읽은 주문처)이 먼저, 없으면 보낸 사람과 본문의 전화번호. AI 근거
    문장도 돌려준다."""
    ai = message.ai if isinstance(message.ai, dict) else {}
    new = services.fresh(draft)
    found: Mapping[str, object] = asdict(new.party) if new else ai.get("party") or {}
    sender = "" if judge.find_phone(draft.sender) else draft.sender
    evidence = found.get("evidence")
    return (
        judge.Party(
            name=str(found.get("name") or sender).strip()[:100],
            phone=str(
                found.get("phone") or judge.find_phone(draft.text) or judge.find_phone(draft.sender)
            )[:32],
            address=str(found.get("address") or "")[:200],
        ),
        [str(s) for s in evidence] if isinstance(evidence, list) else [],
    )


def _ordered() -> list[judge.Ordered]:
    """주문 사본의 (거래처, 품목, 날)."""
    return [
        judge.Ordered(
            str(v.get("customer_code") or "").strip(),
            str(v.get("code") or "").strip(),
            str(v.get("received_at") or "")[:10],
        )
        for _, v in snapshots.rows("orders")
    ]


def _history(sender: str) -> list[judge.Confirmed]:
    """같은 보낸 이의 확인한 건이 어느 거래처였나(90일)."""
    if not sender:
        return []
    found = Message.objects.filter(
        state=Message.State.CONFIRMED,
        decided_at__gte=now() - judge.SENDER_MEMORY,
        draft__sender=sender,
    )
    codes = OrderLine.objects.filter(message__in=found).exclude(customer_code="")
    return [
        judge.Confirmed(code, timezone.localdate(at))
        for code, at in codes.values_list("customer_code", "message__decided_at")
        if at is not None
    ]


def _serialize() -> None:
    """같은 테넌트의 제안 만들기·코드 제안을 한 줄로 세운다(같은 새 손님이 동시에 와도 하나)."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT pg_advisory_xact_lock(hashtext(%s))", [f"proposals:{current_tenant().pk}"]
        )


@transaction.atomic
def consider(message: Message) -> CustomerProposal | None:
    """거래처를 모르는 주문이면 제안을 만들거나 같은 손님의 열린 제안에 묶는다."""
    if ProposalMessage.objects.filter(message=message).exists():
        return None
    draft = drafting.draft_from_dict(message.draft)
    if draft.kind != "order" or draft.customer.code:
        return None
    party, said = _party(message, draft)
    key = judge.name_key(party.name)
    if not key:
        return None
    verdict = judge.judge(
        reference.current(),
        party,
        products={line.code for line in draft.lines if line.code} | set(draft.mentioned_codes),
        ordered=_ordered(),
        history=_history(draft.sender),
        today=timezone.localdate(now()),
    )
    if not verdict.same and draft.customer.candidates:
        return None  # 동명 거래처 — 근거가 없으면 확인 카드의 후보에서 고른다
    _serialize()
    others = CustomerProposal.objects.select_for_update().filter(state__in=OPEN, name_key=key)
    target = judge.bundle_into(
        key, party.phone, [judge.OpenProposal(p.pk, p.name_key, p.phone) for p in others]
    )
    if target:
        earlier = list(
            Message.objects.filter(
                pk__in=ProposalMessage.objects.filter(proposal_id=target).values("message_id")
            ).exclude(pk=message.pk)
        )
        ProposalMessage.objects.create(proposal_id=target, message=message)
        for other in earlier:
            card_changed(other)  # 먼저 올린 카드의 「묶인 건 N」이 바뀐다
        return CustomerProposal.objects.get(pk=target)
    fields = {"name": party.name, "phone": party.phone, "address": party.address}
    if not verdict.same:
        fields["code"] = proposals.propose_code()
    return proposals.propose(
        name_key=key,
        phone=judge.digits(party.phone),
        messages=[message],
        branch=CustomerProposal.Branch.SAME if verdict.same else CustomerProposal.Branch.NEW,
        candidates=verdict.candidates,
        evidence=[*verdict.reasons, *said],
        draft=fields,
    )


def confirmed(message: Message, by: AbstractBaseUser) -> None:
    """거래처를 정해 확인한 건은 열린 제안에서 할 일이 끝났다(#432). 확인 전이거나 거래처를
    기다리는 다른 건이 남으면 이 건만 뺀다(남은 건의 거래처는 「같음」만 바꾼다). 없으면 그
    거래처로 맞춰 닫는다 — 열린 채 남으면 같은 손님의 다음 주문이 「새 거래처」로 묶인다."""
    mine = ProposalMessage.objects.filter(
        message=message, proposal__state__in=(State.PROPOSED, State.DRAFT)
    ).first()
    if mine is None or not message.customer_code:
        return
    others = ProposalMessage.objects.filter(proposal_id=mine.proposal_id).exclude(message=message)
    ids = others.values("message_id")
    if (
        others.filter(message__state__in=Message.OPEN).exists()
        or OrderLine.objects.filter(message_id__in=ids, customer_code="").exists()
    ):
        proposal_id = mine.proposal_id
        mine.delete()
        for other in linked(CustomerProposal.objects.get(pk=proposal_id)):
            card_changed(other)  # 「묶인 건 N」이 줄었다
        return
    match(mine.proposal_id, message.customer_code, by=by, scopes=[proposals.CONFIRM_SCOPE])


def skipped(message: Message, by: AbstractBaseUser) -> None:
    """묶인 건을 모두 버렸으면 아직 열린 제안(제안·초안)은 닫는다. 쓰기에 들어간 제안은 둔다."""
    mine = ProposalMessage.objects.filter(message=message).values("proposal_id")
    for proposal in CustomerProposal.objects.select_for_update().filter(
        pk__in=mine, state__in=(State.PROPOSED, State.DRAFT)
    ):
        others = Message.objects.filter(
            pk__in=ProposalMessage.objects.filter(proposal=proposal).values("message_id")
        )
        if not others.exclude(state=Message.State.SKIPPED).exists():
            proposals.apply(proposal.pk, Event.DISCARD, by=by, scopes=[proposals.WRITE_SCOPE])
        else:
            for other in linked(proposal):
                card_changed(other)


@transaction.atomic
def restored(message: Message) -> None:
    """버린 건을 되살렸는데 그 제안이 버려졌으면 연결을 끊고 다시 판단한다(원장에 기록은 남는다)."""
    ProposalMessage.objects.filter(message=message, proposal__state=State.DISCARDED).delete()
    consider(message)


# ── 사람의 판단 ──────────────────────────────────────────────────────────────────────────


def linked(proposal: CustomerProposal) -> list[Message]:
    ids = ProposalMessage.objects.filter(proposal=proposal).values("message_id")
    return list(
        Message.objects.select_for_update(of=("self",))
        .select_related("paste")
        .filter(pk__in=ids)
        .order_by("pk")
    )


def release(
    proposal: CustomerProposal, code: str, name: str, principal: Principal | None = None
) -> None:
    """거래처 코드가 정해졌다: 확인 전 주문은 그 코드를 고른 상태로, 확인해 둔 주문은 줄에 코드를
    채우고 미뤄 둔 장부 쓰기를 만든다. 부른 쪽 트랜잭션에서 돈다. `principal` 을 주면 거래처가
    바뀐 확인 전 건의 품목을 그 거래처로 다시 읽는다."""
    ref, rows = reference.current(), services.draft_ledger()
    for message in linked(proposal):
        held = _held(message)
        if message.state not in Message.OPEN and not held.exists():
            continue  # 버렸거나, 거래처를 기다리지 않고 끝난 건
        draft = drafting.draft_from_dict(message.draft)
        before = draft.customer.code
        open_ = message.state in Message.OPEN
        again: tuple[str, ...] = ()
        if new := services.fresh(draft):
            if open_:
                reread.pick_customer(ref, new, code, rows)
            else:
                confirming.set_customer(ref, draft, code, rows)
            drafting.unmark(new, "customer")
            if open_ and principal and before != code:
                again = intake_read.queue_again(message, new, principal)
        else:
            confirming.set_customer(ref, draft, code, rows, wordmap.own_unit)
        message.draft = drafting.draft_to_dict(draft)
        flows.save_draft(message, again)
        # 거래처를 기다리던 건의 넘길 일은 코드 없이 만들어졌다.
        Handoff.objects.filter(message=message, customer_code="").update(
            customer_code=message.customer_code
        )
        if message.state == Message.State.CONFIRMED:
            held.update(customer_code=code, customer_name=name)
            writes.enqueue(message.pk)
        card_changed(message)


def _held(message: Message) -> QuerySet[OrderLine]:
    """거래처를 기다리며 장부에 아직 안 쓴 확인 줄."""
    return OrderLine.objects.filter(message=message, customer_code="")


def nothing() -> None:
    """`keep` 을 안 주는 곳(Slack·거래처 쓰기 화면)은 남길 화면 값이 없다."""


@transaction.atomic
def match(
    proposal_id: str,
    code: str,
    *,
    by: AbstractBaseUser,
    scopes: Collection[str],
    keep: Callable[[], None] = nothing,
    principal: Principal | None = None,
) -> Rejected | None:
    """같음·다른 거래처: 장부의 그 거래처로 맞춘다. `keep` 은 받아들여진 단계에서만, 제안을
    잠근 채 부른다(`new`·`discard`·`ledger_writes` 도 같다)."""
    found = Customer.objects.filter(code=code).first()
    proposal, result = proposals.apply(
        proposal_id, Event.MATCH, by=by, scopes=scopes, code=found.code if found else ""
    )
    if isinstance(result, Rejected):
        return result
    assert found is not None
    keep()
    release(proposal, found.code, found.name, principal)
    return None


@transaction.atomic
def new(
    proposal_id: str,
    *,
    by: AbstractBaseUser,
    scopes: Collection[str],
    keep: Callable[[], None] = nothing,
) -> Rejected | None:
    """새 거래처: 등록 초안으로. 코드 제안이 없으면 지금 채운다."""
    _serialize()
    proposal, result = proposals.apply(proposal_id, Event.NEW, by=by, scopes=scopes)
    if isinstance(result, Rejected):
        return result
    keep()
    if "code" not in proposal.draft:
        proposal.draft = {**proposal.draft, "code": proposals.propose_code()}
        proposal.save(update_fields=["draft"])
    for message in linked(proposal):
        card_changed(message)
    return None


@transaction.atomic
def discard(
    proposal_id: str,
    *,
    by: AbstractBaseUser,
    scopes: Collection[str],
    keep: Callable[[], None] = nothing,
    post: QueryDict | None = None,
) -> Rejected | None:
    """버리기(되돌릴 수 없음): 묶인 주문도 버린다. 아직 장부에 안 쓴 확인 줄은 지운다.
    이 버리기로 끝나는 묶음에 빠진 건일 수 있는 줄이 남았으면 `post` 에 봤다는 값이 있어야 하고,
    없으면 `flows.Missing` 으로 아무것도 버리지 않는다(#460)."""
    proposal, result = proposals.apply(proposal_id, Event.DISCARD, by=by, scopes=scopes)
    if isinstance(result, Rejected):
        return result
    keep()
    messages = linked(proposal)
    intake_services.check_missed(_still_open(messages), post)
    for message in messages:
        waited, _ = _held(message).delete()
        if message.state in Message.OPEN or waited:
            intake_services.drop(message.pk, by)
    return None


def _still_open(messages: Sequence[Message]) -> list[Message]:
    return [m for m in messages if m.state in Message.OPEN]


def missed_by_discard(proposal: CustomerProposal) -> list[str]:
    """이 제안을 버리면 끝나는 묶음의 빠진 건일 수 있는 줄 — 버리기 화면이 보인다(#460)."""
    ids = ProposalMessage.objects.filter(proposal=proposal).values("message_id")
    found = Message.objects.select_related("paste").filter(pk__in=ids)
    return intake_services.missed_at_end(_still_open(list(found)))


def has_helper() -> bool:
    return Helper.objects.exists()


# ── 확인 카드 ────────────────────────────────────────────────────────────────────────────

FIELDS = ("name", "code", "phone", "address")  # 등록 초안의 거래처 칸


def unmapped_fields() -> frozenset[str]:
    """확인된 거래처 맞춤에 열이 없어 도우미가 쓰지 않는 칸. 맞춤이 확인되기 전에는 없다."""
    mapped = mapping.confirmed_fields(proposals.SHEET)
    return frozenset() if mapped is None else frozenset({"phone", "address"}) - mapped


@dataclass(frozen=True)
class Form:
    """거절된 거래처 폼: 칸별 오류, 칸이 없는 오류(`head`), 사람이 적은 값."""

    errors: Mapping[str, str] = field(default_factory=dict)
    head: str = ""
    posted: Mapping[str, str] = field(default_factory=dict)

    @property
    def focus(self) -> str:
        """초점을 옮길 첫 오류 칸."""
        return next(iter(self._wrong()), "")

    @property
    def alert(self) -> str:
        """머리 알림 한 줄: `head`, 없으면 칸 오류를 화면 차례로 이은 것."""
        return self.head or " · ".join(self.errors[name] for name in self._wrong())

    def _wrong(self) -> list[str]:
        """오류가 있는 칸, 화면 차례대로."""
        order = ("candidate", "other", "same_code", *FIELDS, flows.SEEN_MISSED)
        return [name for name in order if name in self.errors]


def check_fields(proposal_id: str, values: Mapping[str, str]) -> dict[str, str]:
    """장부에 새 줄이 되기 전 검사: 이름·코드는 필수, 코드는 아직 없는 것."""
    errors: dict[str, str] = {}
    if not values.get("name"):
        errors["name"] = "이름을 적으세요"
    code = values.get("code", "")
    if not code:
        errors["code"] = "코드를 적으세요"
    elif proposals.code_taken(code, proposal_id):
        errors["code"] = f"코드 {code}{korean.eun(code)} 이미 있습니다"
    return errors


@dataclass(frozen=True)
class Panel:
    """확인 카드의 거래처 부분."""

    proposal: CustomerProposal
    bundled: int  # 묶인 건 수

    @property
    def name(self) -> str:
        return name_of(self.proposal)

    @property
    def proposed(self) -> bool:
        return self.proposal.state == State.PROPOSED

    @property
    def drafting(self) -> bool:
        return self.proposal.state == State.DRAFT

    @property
    def state_label(self) -> str:
        return State(self.proposal.state).label

    @property
    def only(self) -> judge.Candidate | None:
        found = self.proposal.candidates
        return found[0] if len(found) == 1 else None

    @property
    def sentence(self) -> str:
        found = self.proposal.candidates
        if self.only:
            name = self.only["name"]
            return f"{name}({self.only['code']}){korean.gwa(name)} 같음"
        return f"후보 {len(found)}곳" if found else "새 거래처"

    @property
    def same_label(self) -> str:
        """「같음」 단추의 낭독 이름."""
        if not self.only:
            return "고른 거래처와 같음"
        name = self.only["name"]
        return f"{name}{korean.gwa(name)} 같음"

    def held(self, picks: Mapping[str, str]) -> dict[str, str]:
        """고르던 곳 가운데 지금 패널에 그 고르는 칸이 있는 것."""
        if self.proposed:
            found = self.proposal.candidates
            # 후보가 하나뿐이면 고르는 칸이 없다
            several = [x["code"] for x in found] if len(found) > 1 else []
            return {
                k: v
                for k, v in picks.items()
                if k == "other" or (k == "candidate" and v in several)
            }
        if self.drafting:
            return {k: v for k, v in picks.items() if k == "same_code"}
        return {}

    @property
    def evidence(self) -> list[str]:
        mine = self.only["reasons"] if self.only else []
        return [*mine, *self.proposal.evidence]


def panels(message_ids: Collection[str]) -> dict[str, Panel]:
    """열린 제안에 묶인 건마다 카드의 거래처 부분."""
    links = list(
        ProposalMessage.objects.filter(
            message_id__in=list(message_ids), proposal__state__in=OPEN
        ).select_related("proposal")
    )
    if not links:
        return {}
    counts: dict[str, int] = {}
    bundled = ProposalMessage.objects.filter(
        proposal_id__in=[x.proposal_id for x in links]
    ).exclude(message__state=Message.State.SKIPPED)
    for proposal_id in bundled.values_list("proposal_id", flat=True):
        counts[proposal_id] = counts.get(proposal_id, 0) + 1
    return {x.message_id: Panel(x.proposal, counts.get(x.proposal_id, 0)) for x in links}
