"""첫 화면과 운영자 관리 화면(테넌트 만들기·첫 관리자·정지·삭제)."""

from urllib.parse import urlencode

from django import forms
from django.conf import settings
from django.contrib.auth.models import User
from django.http import Http404, HttpRequest, HttpResponse, HttpResponseRedirect
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST
from sandcorp_kit.auth import session
from sandcorp_kit.core.errors import NotFound
from sandcorp_kit.core.models import Membership, Tenant
from sandcorp_kit.perm.check import check, current_principal
from sandcorp_kit.perm.roles import RoleProtected, find_membership
from sandcorp_kit.usage.errors import LimitConflict
from sandcorp_kit.usage.limits import MANAGE_SCOPE

from accounts import korean, members, tenancy, tenants
from accounts.access import LOGGED_OUT_KEY, ask_to_log_in, member_page, operator_page
from accounts.models import Invite
from accounts.money import LimitForm, limit_initial, set_monthly_limit, usd
from accounts.notices import NOTICE_KEY, notify
from accounts.screens import NOT_AI, screens
from web import logout_notice

# 키트 소셜 콜백은 시작 때 `next` 가 없으면 JSON 을 돌려준다 — 화면 링크는 늘 돌아갈 곳을 준다.
HOME_LOGIN_URL = f"{settings.LOGIN_URL}?{urlencode({'next': '/'})}"


def home(request: HttpRequest) -> HttpResponse:
    if "state" in request.GET:  # 인증 서버에서 로그아웃하고 돌아왔다
        return logout_notice.returned(request)
    user = request.user
    if not isinstance(user, User):
        left = logout_notice.said(request)
        anonymous = {"tenants": [], "login_url": HOME_LOGIN_URL, "left": left}
        response = render(request, "accounts/home.html", anonymous)
        if logout_notice.COOKIE in request.COOKIES:  # 한 번만 말한다
            response.delete_cookie(logout_notice.COOKIE, samesite="Lax")
        return response
    joined = members.active_tenants(user)
    invites = members.open_invites(user.email)
    operator = members.is_operator(user)
    if len(joined) == 1 and not invites and not operator:
        return redirect(screens().home_url(joined[0].slug))
    context = {
        "tenants": [(t, screens().home_url(t.slug)) for t in joined],
        "invites": invites,
        "operator": operator,
        "notice": request.session.pop(NOTICE_KEY, None),
    }
    return render(request, "accounts/home.html", context)


@require_POST
def log_out(request: HttpRequest) -> HttpResponse:
    """AX 세션을 지우고, 인증 서버의 세션도 끝낼 주소가 있으면 그리로, 없으면 첫 화면으로.
    이미 나간 뒤(다른 탭·세션 만료)에 눌러도 인증 서버에는 묻고 온다.

    인증 서버 주소에는 ID 토큰이 든다 — 응답의 Location 말고는 어디에도 남기지 않는다."""
    was_logged_in = request.user.is_authenticated
    end_session = session.logout(request) if was_logged_in else logout_notice.provider_url()
    request.session[LOGGED_OUT_KEY] = True
    return logout_notice.leave(end_session, "app" if was_logged_in else "ended")


@require_POST
def accept_invite(request: HttpRequest, invite_id: int) -> HttpResponse:
    """초대 받아들이기 — 로그인한 사람이 자기 메일의 열린 초대를 누를 때만."""
    user = request.user
    if not isinstance(user, User):
        return ask_to_log_in(request, "/")
    invite = members.accept_open(user, invite_id)
    if invite is None:
        raise Http404
    # 회사가 하나면 처리함의 알림으로, 여럿이면 첫 화면의 알림으로 뜬다
    notify(request, f"{invite.tenant.name} 초대를 받아들였습니다.")
    return HttpResponseRedirect("/", status=303)


def _not_operator(email: str) -> str:
    """운영자 화면에서 운영자가 관리자가 되는 길은 「첫 관리자는 나」 하나다."""
    if email.strip().lower() in members.operator_emails():
        raise forms.ValidationError("운영자 메일은 넣을 수 없습니다.")
    return email


class TenantForm(forms.Form):
    name = forms.CharField(label="고객사 이름", max_length=200)
    slug = forms.RegexField(
        label="주소 이름",
        regex=rf"^{tenancy.SLUG}$",
        error_messages={"invalid": "영문 소문자·숫자·하이픈(-)만 씁니다."},
    )
    admin_email = forms.EmailField(label="첫 관리자 메일", required=False)
    me = forms.BooleanField(label="첫 관리자는 나", required=False)

    def clean_slug(self) -> str:
        slug: str = self.cleaned_data["slug"]
        if Tenant.objects.filter(slug=slug).exists():
            raise forms.ValidationError("이미 있는 주소 이름입니다.")
        return slug

    def clean_admin_email(self) -> str:
        return _not_operator(self.cleaned_data["admin_email"])

    def clean(self) -> dict[str, object]:
        data = self.cleaned_data
        if "admin_email" in data:  # 메일 칸이 이미 틀렸으면 그 까닭만 보인다
            if data.get("me") and data["admin_email"]:
                self.add_error("admin_email", "「첫 관리자는 나」를 켜면 비워 둡니다.")
            elif not data.get("me") and not data["admin_email"]:
                self.add_error("admin_email", "필수 항목입니다.")
        return data


class AdminEmailForm(forms.Form):
    email = forms.EmailField(label="첫 관리자 메일")

    def clean_email(self) -> str:
        return _not_operator(self.cleaned_data["email"])


MAIL_NOTICE = "ax_mail_notice"


def _mailed(
    request: HttpRequest, sent: bool, invite: Invite, done: str = "", **resend: str
) -> None:
    """초대 메일 결과를 다음 화면 알림으로. 실패면 그 알림에 다시 보내기(`resend` 숨은 칸)."""
    result = "보냈습니다" if sent else "보내지 못했습니다"
    text = f"{done} {invite.email} 에 초대 메일을 {result}.".strip()
    request.session[MAIL_NOTICE] = {"ok": sent, "text": text, **resend}


def _notice(request: HttpRequest) -> dict[str, object] | None:
    notice: dict[str, object] | None = request.session.pop(MAIL_NOTICE, None)
    return notice


OPS_NOTICE = "ax_ops_notice"


@operator_page
def ops_tenants(request: HttpRequest) -> HttpResponse:
    if request.method == "POST" and request.POST.get("action"):
        return _tenant_action(request, request.POST["action"])
    form = TenantForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        return _create_tenant(request, form.cleaned_data)
    return _ops_page(request, form)


def _ops_page(
    request: HttpRequest, form: TenantForm, error: str = "", status: int = 200
) -> HttpResponse:
    found = list(Tenant.objects.order_by("name"))
    occupied = tenants.occupied(found)
    context = {
        "form": form,
        "tenants": [
            (
                t,
                members.first_admin_invite(t),
                t.pk not in occupied,
                screens().operator_url(t.slug),
            )
            for t in found
        ],
        "mail_notice": _notice(request),
        "notice": request.session.pop(OPS_NOTICE, None),
        "error": error,
    }
    return render(request, "accounts/ops_tenants.html", context, status=status)


def _create_tenant(request: HttpRequest, data: dict[str, str]) -> HttpResponse:
    name, slug = data["name"], data["slug"]
    made_text = f"테넌트 「{name}」를 만들었습니다."
    if data["me"]:
        assert isinstance(request.user, User)
        tenants.create_demo(slug=slug, name=name, operator=request.user)
        request.session[OPS_NOTICE] = made_text
    else:
        tenant = members.create_tenant(
            slug=slug,
            name=name,
            admin_email=data["admin_email"],
            by=request.user if request.user.is_authenticated else None,
        )
        made = members.first_admin_invite(tenant)
        assert made is not None
        sent = members.send_invite(made, request.build_absolute_uri("/"))
        _mailed(request, sent, made, made_text, tenant=tenant.slug)
    return HttpResponseRedirect(request.path, status=303)


def _tenant_action(request: HttpRequest, action: str) -> HttpResponse:
    """테넌트 표의 단추. 입력이 틀리거나 지울 수 없으면 같은 화면에 까닭(400·409)."""
    tenant = get_object_or_404(Tenant, slug=request.POST.get("tenant", ""))
    by = request.user if request.user.is_authenticated else None

    def refuse(why: str, status: int = 400) -> HttpResponse:
        return _ops_page(request, TenantForm(), why, status)

    if action == "resend":
        made = members.first_admin_invite(tenant)
        if made is None:
            raise Http404
        members.renew(made)
        sent = members.send_invite(made, request.build_absolute_uri("/"))
        _mailed(request, sent, made, tenant=tenant.slug)
    elif action == "email":
        form = AdminEmailForm(request.POST)
        if not form.is_valid():
            why = " ".join(str(e) for errors in form.errors.values() for e in errors)
            return refuse(f"주소를 바꾸지 못했습니다 · {why}")
        try:
            made = tenants.change_first_admin(tenant, form.cleaned_data["email"], by)
        except NotFound:
            raise Http404 from None
        except members.AlreadyMember:
            return refuse("주소를 바꾸지 못했습니다 · 이미 들어온 사람입니다.")
        sent = members.send_invite(made, request.build_absolute_uri("/"))
        _mailed(request, sent, made, tenant=tenant.slug)
    elif action in ("suspend", "restore"):
        status = Tenant.Status.SUSPENDED if action == "suspend" else Tenant.Status.ACTIVE
        tenants.set_status(tenant, status, by)
        word = "정지했습니다" if action == "suspend" else "되살렸습니다"
        request.session[OPS_NOTICE] = f"「{tenant.name}」{korean.eul(tenant.name)} {word}."
    elif action == "delete":
        if request.POST.get("confirm", "").strip() != tenant.name.strip():
            return refuse("이름이 달라 지우지 않았습니다.")
        name = tenant.name
        try:
            tenants.delete_empty(tenant, by)
        except tenants.NotEmpty as e:
            return refuse(str(e), 409)
        request.session[OPS_NOTICE] = f"「{name}」{korean.eul(name)} 지웠습니다."
    else:
        raise Http404
    return HttpResponseRedirect(request.path, status=303)


class InviteForm(forms.Form):
    email = forms.EmailField(label="메일")
    role = forms.ChoiceField(
        label="역할",
        choices=[(Invite.Role.STAFF, "직원"), (Invite.Role.ADMIN, "관리자")],
    )


NOTICE = "ax_settings_notice"
"""설정 화면 다음 그림에 한 번 띄울 상태 알림(한도·초대 취소·막기·되살리기)."""
NOTICE_REFUSED = "ax_settings_notice_refused"
"""막기·되살리기가 역할 보호 규칙에 거절됐다 — 알림을 alert 로 읽히고 초점을 준다."""
NOTICE_FOCUS = "ax_settings_notice_focus"
"""한도를 바꾼 뒤 다음 그림이 초점을 상태 알림으로 옮긴다."""


def _limit(request: HttpRequest) -> LimitForm | HttpResponse:
    """한도 바꾸기 POST — 바뀌면 303, 틀리면 다시 그릴 폼. 스코프 없으면 키트가 403."""
    principal = current_principal(request)
    form = LimitForm(request.POST)
    if form.is_valid():
        try:
            set_monthly_limit(principal, form)
        except LimitConflict:
            # 지금 값·판으로 다시 채운다(까닭은 그대로).
            form = LimitForm({**limit_initial(), "reason": form.cleaned_data["reason"]})
            form.is_valid()
            form.add_error(
                None, "그새 다른 사람이 한도를 바꿨습니다. 지금 값을 보고 다시 바꾸세요."
            )
        else:
            request.session[NOTICE] = f"월 AI 한도를 {usd(form.cleaned_data['usd'])} 로 바꿨습니다."
            request.session[NOTICE_FOCUS] = True
            return HttpResponseRedirect(request.path, status=303)
    return form


def _member_action(request: HttpRequest, action: str) -> HttpResponse:
    """초대 취소·구성원 막기·되살리기. 테넌트 밖 대상은 404, 역할 보호 규칙은 같은 화면 알림."""
    principal = current_principal(request)
    by = request.user if request.user.is_authenticated else None
    if action == "cancel":
        canceled = members.cancel_invite(request.POST.get("email", ""), by)
        if canceled is None:
            raise Http404
        request.session[NOTICE] = f"{canceled.email} 초대를 취소했습니다."
    else:
        try:
            membership_id = int(request.POST.get("membership", ""))
        except ValueError:
            raise Http404 from None
        change = members.block if action == "block" else members.restore
        try:
            done = change(principal, membership_id)
        except RoleProtected:
            request.session[NOTICE] = members.refusal(principal, membership_id, action)
            request.session[NOTICE_REFUSED] = True
        else:
            word = "막았습니다" if action == "block" else "되살렸습니다"
            request.session[NOTICE] = f"{done.user.email}{korean.eul(done.user.email)} {word}."
    return HttpResponseRedirect(request.path, status=303)


MEMBER_ACTIONS = ("cancel", "block", "restore")


@member_page("member.manage")
def tenant_members(request: HttpRequest, slug: str) -> HttpResponse:
    """설정(관리자만): 직원·초대, 흐름 값(읽기 전용), 월 AI 한도(`usage.manage`)."""
    limit_form: LimitForm | None = None
    if request.method == "POST" and request.POST.get("action") == "limit":
        done = _limit(request)
        if isinstance(done, HttpResponse):
            return done
        limit_form = done
    if request.method == "POST" and request.POST.get("action") in MEMBER_ACTIONS:
        return _member_action(request, request.POST["action"])
    if request.method == "POST" and request.POST.get("action") == "resend":
        made = members.open_invite(request.POST.get("email", ""))
        if made is None:
            raise Http404
        members.renew(made)
        sent = members.send_invite(made, request.build_absolute_uri("/"))
        _mailed(request, sent, made, email=made.email)
        return HttpResponseRedirect(request.path, status=303)
    form = InviteForm((request.POST or None) if limit_form is None else None)
    if request.method == "POST" and form.is_valid():
        try:
            made = members.invite(
                form.cleaned_data["email"],
                form.cleaned_data["role"],
                request.user if request.user.is_authenticated else None,
            )
        except members.AlreadyMember as e:
            blocked = e.args[1] == Membership.Status.DISABLED
            form.add_error("email", "막힌 사람입니다." if blocked else "이미 들어온 사람입니다.")
        else:
            sent = members.send_invite(made, request.build_absolute_uri("/"))
            _mailed(request, sent, made, email=made.email)
            return HttpResponseRedirect(request.path, status=303)
    rows = members.roster(request.user.pk)
    summary = screens().flow_summary()
    can_limit = bool(check(current_principal(request), MANAGE_SCOPE))
    if can_limit and limit_form is None:
        limit_form = LimitForm(initial=limit_initial())
    context = screens().context(request, "settings") | {
        "flow_settings_url": screens().flow_settings_url(slug),
        "form": form,
        "limit_form": limit_form if can_limit else None,
        "notice": request.session.pop(NOTICE, None),
        "notice_focus": request.session.pop(NOTICE_FOCUS, False),
        "notice_refused": request.session.pop(NOTICE_REFUSED, False),
        "mail_notice": _notice(request),
        "rows": rows,
        "flow": [(k, v) for k, v in summary if k != NOT_AI],
        "ai_on": ("AI 후보", "켜짐") in summary,
        "not_ai": [x for k, v in summary if k == NOT_AI for x in v.split(", ") if v != "없음"],
    }
    failed = form.errors or (limit_form is not None and limit_form.errors)
    return render(request, "accounts/members.html", context, status=400 if failed else 200)


@member_page("member.manage")
def tenant_roles(request: HttpRequest, slug: str) -> HttpResponse:
    """설정 > 관리 역할(관리자만): 직원마다 「거래처 장부 쓰기」 주기·거두기."""
    error, status = "", 200
    if request.method == "POST":
        try:
            membership_id = int(request.POST.get("membership", ""))
        except ValueError:
            raise Http404 from None
        allowed = bool(request.POST.get("allowed"))
        try:
            members.set_ledger_writer(current_principal(request), membership_id, allowed)
        except NotFound:
            raise Http404 from None
        except members.StaffOnly as e:
            error, status = f"저장하지 못했습니다 · {e}", 409
        else:
            email = find_membership(membership_id).user.email
            word = "줌" if allowed else "거둠"
            notify(request, f"{email} · 거래처 장부 쓰기 {word}", focus=_spot(membership_id))
            return HttpResponseRedirect(request.path, status=303)
    context = screens().context(request, "settings") | {
        "flow_settings_url": screens().flow_settings_url(slug),
        "staff": [(s, _spot(s.membership_id)) for s in members.ledger_staff()],
        "error": error,
    }
    return render(request, "accounts/roles.html", context, status=status)


def _spot(membership_id: int) -> str:
    """저장한 뒤 초점이 돌아갈 체크칸 이름."""
    return f"writer-{membership_id}"
