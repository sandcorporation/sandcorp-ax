"""첫 화면과 운영자 관리 화면(테넌트·첫 관리자 만들기)."""

from django import forms
from django.contrib.auth.models import User
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.shortcuts import redirect, render
from sandcorp_kit.core.models import Tenant

from accounts import members
from accounts.access import operator_page


def home(request: HttpRequest) -> HttpResponse:
    user = request.user
    if not isinstance(user, User):
        return render(request, "accounts/home.html", {"tenants": []})
    members.accept_pending(user)
    tenants = members.active_tenants(user)
    if len(tenants) == 1 and not user.is_staff:
        return redirect("orders:inbox", slug=tenants[0].slug)
    return render(request, "accounts/home.html", {"tenants": tenants})


class TenantForm(forms.Form):
    name = forms.CharField(label="고객사 이름", max_length=200)
    slug = forms.SlugField(label="주소 이름", max_length=63)
    admin_email = forms.EmailField(label="첫 관리자 메일")

    def clean_slug(self) -> str:
        slug: str = self.cleaned_data["slug"].lower()
        if Tenant.objects.filter(slug=slug).exists():
            raise forms.ValidationError("이미 있는 주소 이름입니다.")
        return slug


@operator_page
def ops_tenants(request: HttpRequest) -> HttpResponse:
    form = TenantForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        members.create_tenant(
            slug=form.cleaned_data["slug"],
            name=form.cleaned_data["name"],
            admin_email=form.cleaned_data["admin_email"],
            by=request.user if request.user.is_authenticated else None,
        )
        return HttpResponseRedirect(request.path, status=303)
    tenants = Tenant.objects.order_by("name")
    return render(request, "accounts/ops_tenants.html", {"form": form, "tenants": tenants})
