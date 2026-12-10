"""첫 화면과 운영자 관리 화면(테넌트·첫 관리자 만들기)."""

from urllib.parse import urlencode

from django import forms
from django.conf import settings
from django.contrib.auth.models import User
from django.contrib.auth.views import redirect_to_login
from django.http import Http404, HttpRequest, HttpResponse, HttpResponseRedirect
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST
from sandcorp_kit.core.models import Tenant

from accounts import members, tenancy
from accounts.access import member_page, operator_page
from accounts.models import Invite
from intake import shell
from intake.ops import NOT_AI, flow_summary


# 키트 소셜 콜백은 시작 때 `next` 가 없으면 JSON 을 돌려준다 — 화면 링크는 늘 돌아갈 곳을 준다.
HOME_LOGIN_URL = f"{settings.LOGIN_URL}?{urlencode({'next': '/'})}"


def home(request: HttpRequest) -> HttpResponse:
    user = request.user
    if not isinstance(user, User):
        return render(request, "accounts/home.html", {"tenants": [], "login_url": HOME_LOGIN_URL})
    tenants = members.active_tenants(user)
    invites = members.open_invites(user.email)
    operator = members.is_operator(user)
    if len(tenants) == 1 and not invites and not operator:
        return redirect("intake:inbox", slug=tenants[0].slug)
    context = {
        "tenants": tenants,
        "invites": invites,
        "operator": operator,
        "login_url": HOME_LOGIN_URL,
    }
    return render(request, "accounts/home.html", context)


@require_POST
def accept_invite(request: HttpRequest, invite_id: int) -> HttpResponse:
    """초대 받아들이기 — 로그인한 사람이 자기 메일의 열린 초대를 누를 때만."""
    user = request.user
    if not isinstance(user, User):
        return redirect_to_login("/", settings.LOGIN_URL)
    if members.accept_open(user, invite_id) is None:
        raise Http404
    return HttpResponseRedirect("/", status=303)


class TenantForm(forms.Form):
    name = forms.CharField(label="고객사 이름", max_length=200)
    slug = forms.RegexField(
        label="주소 이름",
        regex=rf"^{tenancy.SLUG}$",
        error_messages={"invalid": "영문 소문자·숫자·하이픈(-)만 씁니다."},
    )
    admin_email = forms.EmailField(label="첫 관리자 메일")

    def clean_slug(self) -> str:
        slug: str = self.cleaned_data["slug"]
        if Tenant.objects.filter(slug=slug).exists():
            raise forms.ValidationError("이미 있는 주소 이름입니다.")
        return slug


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


@operator_page
def ops_tenants(request: HttpRequest) -> HttpResponse:
    if request.method == "POST" and request.POST.get("action") == "resend":
        tenant = get_object_or_404(Tenant, slug=request.POST.get("tenant", ""))
        made = members.first_admin_invite(tenant)
        if made is None:
            raise Http404
        sent = members.send_invite(made, request.build_absolute_uri("/"))
        _mailed(request, sent, made, tenant=tenant.slug)
        return HttpResponseRedirect(request.path, status=303)
    form = TenantForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        tenant = members.create_tenant(
            slug=form.cleaned_data["slug"],
            name=form.cleaned_data["name"],
            admin_email=form.cleaned_data["admin_email"],
            by=request.user if request.user.is_authenticated else None,
        )
        made = members.first_admin_invite(tenant)
        assert made is not None
        sent = members.send_invite(made, request.build_absolute_uri("/"))
        _mailed(
            request, sent, made, f"테넌트 「{tenant.name}」를 만들었습니다.", tenant=tenant.slug
        )
        return HttpResponseRedirect(request.path, status=303)
    tenants = [(t, members.first_admin_invite(t)) for t in Tenant.objects.order_by("name")]
    context = {"form": form, "tenants": tenants, "mail_notice": _notice(request)}
    return render(request, "accounts/ops_tenants.html", context)


class InviteForm(forms.Form):
    email = forms.EmailField(label="메일")
    role = forms.ChoiceField(
        label="역할",
        choices=[(Invite.Role.STAFF, "직원"), (Invite.Role.ADMIN, "관리자")],
    )


@member_page("member.manage")
def tenant_members(request: HttpRequest, slug: str) -> HttpResponse:
    """설정(관리자만): 직원·초대와 흐름 값(읽기 전용)."""
    if request.method == "POST" and request.POST.get("action") == "resend":
        made = members.open_invite(request.POST.get("email", ""))
        if made is None:
            raise Http404
        sent = members.send_invite(made, request.build_absolute_uri("/"))
        _mailed(request, sent, made, email=made.email)
        return HttpResponseRedirect(request.path, status=303)
    form = InviteForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        try:
            made = members.invite(
                form.cleaned_data["email"],
                form.cleaned_data["role"],
                request.user if request.user.is_authenticated else None,
            )
        except members.AlreadyMember:
            form.add_error("email", "이미 들어온 사람입니다.")
        else:
            sent = members.send_invite(made, request.build_absolute_uri("/"))
            _mailed(request, sent, made, email=made.email)
            return HttpResponseRedirect(request.path, status=303)
    rows = members.roster()
    summary = flow_summary()
    context = shell.context(request, "settings") | {
        "form": form,
        "mail_notice": _notice(request),
        "rows": rows,
        "flow": [(k, v) for k, v in summary if k != NOT_AI],
        "not_ai": [x for k, v in summary if k == NOT_AI for x in v.split(", ") if v != "없음"],
    }
    return render(request, "accounts/members.html", context, status=400 if form.errors else 200)
