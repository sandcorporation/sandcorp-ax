"""직원 확인함 화면과 API(`/t/<slug>/…`)."""

from django import forms
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect, JsonResponse
from django.shortcuts import render
from sandcorp_kit.core.context import current_tenant

from accounts.access import member_api, member_page
from orders import services
from orders.models import Paste


class PasteForm(forms.Form):
    text = forms.CharField(label="받은 글", widget=forms.Textarea(attrs={"rows": 6}), strip=True)


@member_page("orders.paste")
def inbox(request: HttpRequest, slug: str) -> HttpResponse:
    form = PasteForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        assert request.user.is_authenticated
        services.receive_paste(form.cleaned_data["text"], request.user)
        return HttpResponseRedirect(request.path, status=303)
    pastes = Paste.objects.all()[:20]
    context = {"tenant": current_tenant(), "form": form, "pastes": pastes}
    return render(request, "orders/inbox.html", context)


@member_api("orders.read")
def api_pastes(request: HttpRequest, slug: str) -> HttpResponse:
    items = [
        {"id": p.id, "text": p.text, "pasted_at": p.pasted_at.isoformat()}
        for p in Paste.objects.all()[:100]
    ]
    return JsonResponse({"items": items})
