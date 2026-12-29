"""직원 화면의 공통 틀: 사이드 메뉴·상단 줄·띠·알림.

틀이 가진 자리(확인할 건·쓰기 상태·넘길 일·설정·흐름 설정)와
흐름이 꽂는 자리(출력물·확인 필요 보기)를
권한에 따라 메뉴로 만든다. 화면마다 `context(request, "<key>")` 를 문맥에 더한다.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from django.db.models import QuerySet
from django.http import HttpRequest
from django.urls import reverse
from sandcorp_kit.ai.usage import MONTHLY_COST_RULE
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import current_tenant
from sandcorp_kit.mailbox.models import MailConnection
from sandcorp_kit.perm.check import Allowed, check, current_principal
from sandcorp_kit.usage.models import UsageLimit

from accounts.money import LIMIT_STOPS, monthly_limit
from accounts.notices import NOTICE_KEY
from connector import snapshots
from connector.models import Helper, Write
from intake import flows, replies, report, slack_link, writes
from intake.models import FlowSettings, LedgerEntry, Message

HELPER_STALE = timedelta(minutes=2)  # 도우미는 5초마다 온다 — 2분 안 오면 꺼짐
ADMIN_TABS = ("settings", "flow_settings", "mailbox", "ledger_map", "report")


@dataclass(frozen=True)
class NavItem:
    key: str
    label: str
    href: str
    count: int | None = None
    current: bool = False
    mark: str = ""  # 메뉴 옆 경고 표시(예: Slack 알림 멈춤 `slack`, 메일 연결 끊김 `mail`)
    icon: str = ""  # 비우면 `key` 의 아이콘
    unit: str = "건"  # 수 뒤에 붙는 말 — 숫자만으로는 무엇의 수인지 모른다(#131-11)

    @property
    def count_name(self) -> str:
        """수의 이름(「쓰기 상태 2건 대기」) — 툴팁·낭독에 쓴다."""
        return f"{self.label} {self.count}{self.unit}"

    @property
    def mark_text(self) -> str:
        """점과 함께 보이고 메뉴 이름에도 들어가는 말 — 메일 연결 끊김(#198)."""
        return "끊김" if self.mark == "mail" else ""


@dataclass(frozen=True)
class NavGroup:
    title: str
    items: list[NavItem]


@dataclass(frozen=True)
class HelperState:
    on: bool
    seen: bool
    copy_at: datetime | None
    mismatches: int = 0


def can(request: HttpRequest, scope: str) -> bool:
    return isinstance(check(current_principal(request), scope), Allowed)


@dataclass(frozen=True)
class WritesTab:
    label: str
    href: str
    count: int
    current: bool


def writes_tabs(request: HttpRequest, flow: flows.Flow, *, extra: bool = False) -> list[WritesTab]:
    """쓰기 상태 화면의 갈래: 업무의 장부와, 권한이 있으면 업무가 따로 쓰는 장부(`extra`).
    갈래가 하나면 빈 목록."""
    side = flow.extra_writes
    if side is None or not can(request, flow.extra_writes_scope):
        return []
    side_url = reverse(side.url, kwargs={"slug": current_tenant().slug})
    return [
        WritesTab(flow.noun, flow_url("writes", flow), _open_writes(flow), not extra),
        WritesTab(side.label, side_url, flow.extra_writes_count(), extra),
    ]


def _open_writes(flow: flows.Flow) -> int:
    open_ = Write.objects.filter(status__in=writes.OPEN, message__paste__flow=flow.key)
    return open_.count() + sum(1 for x in flow.loose_writes() if not x.closed)


def _writes_count(request: HttpRequest, flow: flows.Flow) -> int:
    """메뉴의 쓰기 상태 수: 끝나지 않은 쓰기, 쓰기를 미룬 건, 권한이 있으면 따로 쓰는 장부의 것."""
    count = _open_writes(flow) + flow.held_count()
    if flow.extra_writes and can(request, flow.extra_writes_scope):
        count += flow.extra_writes_count()
    return count


def helper_state() -> HelperState:
    helper = Helper.objects.first()
    snap = snapshots.last_read()
    copy_at = snap.read_at if snap else None
    twice = snapshots.mismatch_count() if snap else 0
    if helper is None:
        return HelperState(on=False, seen=False, copy_at=copy_at, mismatches=twice)
    on = now() - helper.seen_at < HELPER_STALE
    return HelperState(on=on, seen=True, copy_at=copy_at, mismatches=twice)


def ai_limited() -> bool:
    """지금 걸린 월 한도로 막혀 있나 — 이번 달 비용이 한도 이상이거나, 한도를 마지막으로 바꾼
    뒤에 이번 달 한도로 멈춘 건이 있다(키트는 예약 상한으로 막으므로 비용이 조금 모자라도 막힌다).
    한도를 올리면 그 전의 멈춤은 경고로 남지 않는다."""
    limit = monthly_limit()
    if limit is None:
        return False
    month = report.month_of(None)
    if report.ai_cost(month) >= limit:
        return True
    start, end = report.bounds(month)
    changed = (
        UsageLimit.objects.filter(rule_key=MONTHLY_COST_RULE)
        .values_list("updated_at", flat=True)
        .first()
    )
    if changed is not None:
        start = max(start, changed)
    return LedgerEntry.objects.filter(
        action=LedgerEntry.Action.AI_LIMITED, at__gte=start, at__lt=end
    ).exists()


def flow_url(name: str, flow: flows.Flow) -> str:
    """그 업무의 확인할 건(`inbox`)·쓰기 상태(`writes`) 주소 — 문맥 테넌트."""
    return reverse(f"intake:flow_{name}", kwargs={"slug": current_tenant().slug, "flow": flow.key})


def case_url(message: Message, flow: flows.Flow | None = None, *, from_list: bool = False) -> str:
    """건 하나의 주소. 웹 목록·넘길 일·앞 건·Slack 카드.

    확인한 건은 그 업무의 건 읽기(`w/<업무>/c/<건>/`) — 확인할 건은 열린 건만 그린다. 그 밖(확인
    전·보류·버림)은 그 업무의 확인할 건에서 그 건(`?m=`); `from_list` 면 목록에서 연 건처럼 제목에
    초점. `flow` 는 이미 아는 그 건의 업무(없으면 찾는다).
    """
    flow = flow or flows.of(message)
    if message.state == Message.State.CONFIRMED:
        return reverse(
            "intake:flow_case",
            kwargs={"slug": current_tenant().slug, "flow": flow.key, "message_id": message.pk},
        )
    tail = "&from=list" if from_list else ""
    return f"{flow_url('inbox', flow)}?m={message.pk}{tail}"


def flow_of(request: HttpRequest) -> flows.Flow:
    """화면이 고른 업무(`request.ax_flow`), 고르지 않았으면 첫 켜진 업무."""
    chosen = getattr(request, "ax_flow", None)
    return chosen if isinstance(chosen, flows.Flow) else flows.current()


def _flow_picker(flow: flows.Flow) -> NavGroup | None:
    """업무 고르기: 켜진 업무(지금 업무가 꺼졌어도 함께)가 둘 이상이면."""
    shown = flows.enabled()
    if all(f.key != flow.key for f in shown):
        shown.append(flow)
    if len(shown) < 2:
        return None
    items = [
        NavItem("flow", f.label, flow_url("inbox", f), current=f.key == flow.key, icon=f.icon)
        for f in shown
    ]
    return NavGroup("업무", items)


def slack_stopped() -> bool:
    """연결했던 Slack 이 다시 연결을 기다린다 — 알림이 멈췄다. 연결한 적 없으면 False."""
    return slack_link.link().connection().state == "revoked"


def _cut_connections() -> QuerySet[MailConnection]:
    """다시 연결을 기다리는(끊김) 메일함. 사용자가 끊은 연결은 아니다."""
    return MailConnection.objects.filter(status=MailConnection.Status.NEEDS_RECONNECT)


def mail_cut() -> bool:
    """연결한 메일함이 끊겼다 — 그동안 메일함 길로 받고 보내지 못한다(#198, 명세 #101
    「끊김 표시」)."""
    return _cut_connections().exists()


def mail_cut_stops_work() -> bool:
    """켜진 업무가 끊긴 연결을 실제로 쓰거나, 그 연결로 나갈 대기 답장이 남아 있다(#208,
    #148-44 — 업무를 우리 발송으로 바꿨어도 옛 연결의 대기 답장은 다시 연결될 때까지 안 나간다)."""
    ids = list(_cut_connections().values_list("pk", flat=True))
    return FlowSettings.using_mailbox(ids).filter(enabled=True).exists() or any(
        replies.waiting(i).exists() for i in ids
    )


def _nav(
    request: HttpRequest, flow: flows.Flow, stopped: bool = False, cut: bool = False
) -> list[NavGroup]:
    slug = current_tenant().slug

    def url(name: str) -> str:
        return reverse(name, kwargs={"slug": slug})

    groups: list[NavGroup] = []
    if can(request, "intake.paste") and (picker := _flow_picker(flow)):
        groups.append(picker)
    if can(request, "intake.paste"):
        groups.append(
            NavGroup(
                "",
                [
                    NavItem(
                        "inbox",
                        "확인할 건",
                        flow_url("inbox", flow),
                        Message.objects.filter(
                            state__in=Message.OPEN, paste__flow=flow.key
                        ).count(),
                    ),
                    NavItem(
                        "writes",
                        flow.writes_label,
                        flow_url("writes", flow),
                        _writes_count(request, flow),
                        unit="건 대기",
                    ),
                    NavItem("handoffs", "넘길 일", url("intake:handoffs")),
                ],
            )
        )
        own = []
        if flow.output:
            own.append(NavItem("output", flow.output.label, url(flow.output.url)))
        if flow.review:
            own.append(
                NavItem("review", flow.review.label, url(flow.review.url), flow.review_count())
            )
        if flow.directory:
            own.append(NavItem("directory", flow.directory.label, url(flow.directory.url)))
        if flow.words and can(request, "flow.manage"):
            own.append(NavItem("words", flow.words.label, url(flow.words.url)))
        if own:
            groups.append(NavGroup(flow.label, own))
    admin = []
    if can(request, "member.manage"):
        admin.append(NavItem("settings", "직원·AI 한도", url("accounts:members")))
    if can(request, "flow.manage"):
        admin.append(
            NavItem(
                "flow_settings",
                "흐름 설정",
                url("intake:flow_settings"),
                mark="slack" if stopped else "",
            )
        )
        admin.append(
            NavItem("mailbox", "메일 연결", url("intake:mailbox"), mark="mail" if cut else "")
        )
        admin.append(
            NavItem("ledger_map", "장부 칸 맞추기", url("intake:ledger_map"), icon="writes")
        )
    if can(request, "member.manage"):
        admin.append(NavItem("report", "보고서", url("intake:report")))
    if admin:
        groups.append(NavGroup("관리", admin))
    return groups


def _my_tenants(request: HttpRequest) -> list[dict[str, Any]]:
    """회사 전환 목록: 이 사용자의 활성 멤버십 회사(정지된 회사 제외), 첫 화면과 같은 규칙."""
    from accounts import members

    user = request.user
    if not user.is_authenticated:
        return []
    here = current_tenant().pk
    return [
        {
            "name": t.name,
            "href": reverse("intake:inbox", kwargs={"slug": t.slug}),
            "current": t.pk == here,
        }
        for t in members.active_tenants(user)
    ]


def _toast(request: HttpRequest) -> dict[str, Any] | None:
    """알림(`accounts.notices.notify`)에 되살리기·되돌리기 주소를 붙인다."""
    toast: dict[str, Any] | None = request.session.pop(NOTICE_KEY, None)
    if toast is None:
        return None
    slug = current_tenant().slug
    if toast["undo"]:
        kwargs = {"slug": slug, "message_id": toast["undo"]}
        toast["undo_url"] = reverse("intake:decide", kwargs=kwargs)
    if toast["reopen"]:
        toast["reopen_url"] = reverse("intake:handoffs", kwargs={"slug": slug})
    return toast


def context(request: HttpRequest, tab: str, title: str = "") -> dict[str, Any]:
    """공통 틀 문맥. `tab` 은 메뉴에서 지금 쪽, `title` 은 경로 끝 이름."""
    flow = flow_of(request)
    stopped = slack_stopped()
    cut = mail_cut()
    nav = _nav(request, flow, stopped, cut)
    label = title or next((i.label for g in nav for i in g.items if i.key == tab), "")
    section = "관리" if tab in ADMIN_TABS else flow.label
    user = request.user
    name = (user.get_full_name() if hasattr(user, "get_full_name") else "") or (
        getattr(user, "email", "") or ""
    ).split("@")[0]
    return {
        "tenant": current_tenant(),
        "tab": tab,
        "page_title": label,
        "crumb_section": section,
        "crumb_section_url": "",  # 위치 줄 업무 칸을 링크로 할 화면(건 보기)만 채운다
        "nav": nav,
        "flow_def": flow,
        "inbox_url": flow_url("inbox", flow),
        "writes_url": flow_url("writes", flow),
        "can_manage": can(request, "member.manage"),
        "can_flow": can(request, "flow.manage"),
        "my_tenants": _my_tenants(request),
        "me_name": name,
        "me_role": "관리자" if can(request, "member.manage") else "직원",
        "helper": helper_state(),
        "ai_limited": ai_limited(),
        "ai_limit_stops": LIMIT_STOPS,
        "slack_stopped": stopped,
        "slack_fix_url": (
            reverse("intake:flow_settings", kwargs={"slug": current_tenant().slug}) + "#sl-h"
            if stopped and can(request, "flow.manage")
            else ""
        ),
        # 메일 연결 끊김: 고칠 수 있는 관리자는 띠와 링크, 직원은 그 연결로 일이 멈출 때만 한 줄
        "mail_fix_url": (
            reverse("intake:mailbox", kwargs={"slug": current_tenant().slug})
            if cut and can(request, "flow.manage")
            else ""
        ),
        # 메일 연결 화면은 끊김을 카드가 말한다 — 같은 화면을 가리키는 띠를 또 두지 않는다(#148-36)
        "mail_cut": cut
        and tab != "mailbox"
        and (can(request, "flow.manage") or mail_cut_stops_work()),
        "toast": _toast(request),
    }
