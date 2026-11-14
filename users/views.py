from django.contrib import messages
from django.contrib.auth import authenticate, login, logout
from django.contrib.auth.decorators import login_required
from django.http import HttpResponse
from django.http.response import HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from tracker.digest import build_digest, render_digest, send_digest


def login_view(request):
    if request.method == "POST":
        username = request.POST.get("username")
        password = request.POST.get("password")
        user = authenticate(request, username=username, password=password)
        if user is not None:
            login(request, user)
            # Back to the page that sent them here, like the potatoq dashboard, but never to another site
            next_url = request.POST.get("next", "")
            if not url_has_allowed_host_and_scheme(next_url, {request.get_host()}, require_https=request.is_secure()):
                next_url = "/"
            return HttpResponseRedirect(next_url)
        return render(
            request,
            "users/login.html",
            {"message": "Invalid login"},
            status=400,
        )
    return render(request, "users/login.html")


def logout_view(request):
    logout(request)
    return HttpResponseRedirect("/")


@login_required
def settings(request):
    if request.method == "POST":
        request.user.public_report = request.POST.get("public_report") == "on"
        request.user.weekly_email = request.POST.get("weekly_email") == "on"
        request.user.email = request.POST.get("email", request.user.email).strip()
        request.user.save(update_fields=["public_report", "weekly_email", "email"])
        return HttpResponseRedirect(reverse("settings"))
    report_url = request.build_absolute_uri(reverse("report", args=[request.user.username, timezone.localdate().year]))
    return render(request, "users/settings.html", {"report_url": report_url, "nav": "settings"})


@login_required
def weekly_email_preview(request):
    _, html = render_digest(build_digest(request.user))
    return HttpResponse(html)


@login_required
@require_POST
def weekly_email_send(request):
    if send_digest(request.user):
        messages.success(request, f"Sent last week's email to {request.user.email}.")
    else:
        messages.error(request, "Nothing sent: add an email address and a goal for this year first.")
    return HttpResponseRedirect(reverse("settings"))
