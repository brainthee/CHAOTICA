from django.contrib.auth.decorators import login_not_required
from urllib.parse import urlencode
import logging

from django.contrib import messages
from django.contrib.auth import login, authenticate
from django.shortcuts import render, redirect
from django.template import loader
from django.http import (
    HttpResponseForbidden,
    JsonResponse,
    HttpResponse,
)
from ..forms.common import (
    ChaoticaUserForm,
    InviteUserForm,
)
from ..models import User, UserInvitation
from ..utils import is_valid_uuid
from ..views import page_defaults
from django.contrib.auth.decorators import login_required
from django.shortcuts import get_object_or_404
from constance import config
from django.views.decorators.http import require_http_methods
from django.contrib.auth import views as auth_views
from django.urls import reverse
from django.utils import timezone

logger = logging.getLogger(__name__)


@login_not_required
def resilient_adfs_login(request, *args, **kwargs):
    """Front ``/oauth2/login`` so a broken ADFS redirect degrades gracefully.

    ``django_auth_adfs``'s login view 500s if it can't build the authorize
    redirect (e.g. the provider's OpenID discovery endpoint is unreachable or
    misconfigured) — Sentry CHAOTICA-YK. On the happy path we delegate to the
    real view unchanged; on failure we send the user to the local login page
    with a message (``?sso_error=1`` so LoginView doesn't just bounce them
    straight back into ADFS and loop).
    """
    from django_auth_adfs.views import OAuth2LoginView

    try:
        return OAuth2LoginView.as_view()(request, *args, **kwargs)
    except Exception:
        logger.exception("ADFS login redirect failed; falling back to local login")
        messages.error(
            request,
            "Single sign-on is temporarily unavailable. "
            "Please try again shortly, or use local login if enabled.",
        )
        # Keep where they were going; LoginView re-validates it.
        query = {"sso_error": 1}
        if request.GET.get("next"):
            query["next"] = request.GET["next"]
        return redirect(reverse("login") + "?" + urlencode(query))


class LoginView(auth_views.LoginView):
    def get(self, request, *args, **kwargs):
        # Skip the auto-bounce to ADFS when we've just fallen back from a failed
        # SSO attempt (resilient_adfs_login), otherwise the user loops.
        if (
            config.ADFS_ENABLED
            and config.ADFS_AUTO_LOGIN
            and not request.GET.get("sso_error")
        ):
            # Build ADFS URL with next parameter
            adfs_url = reverse("django_auth_adfs:login")
            try:
                # This method already validates the next parameter
                success_url = self.get_success_url()
            except:
                success_url = None

            if success_url:
                adfs_url += "?" + urlencode({"next": success_url})
            return redirect(adfs_url)

        return super().get(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context = {**context, **page_defaults(self.request)}
        return context


# Answers a signed-out caller with a 401 (see the docstring).
@login_not_required
@require_http_methods(["GET"])
def session_status(request):
    """Is this browser still signed in, and for how long?

    Polled by ``templates/js/session.js`` when a tab regains focus and when the
    session is due to end. Deliberately not ``login_required``: a signed-out
    caller gets a 401 rather than a redirect to the login page. A GET doesn't
    modify the session, so checking never extends it.
    """
    if not request.user.is_authenticated:
        return JsonResponse({"authenticated": False}, status=401)
    expires_in = None
    key = request.session.session_key
    if key:
        expire_date = (
            request.session.get_model_class()
            .objects.filter(session_key=key)
            .values_list("expire_date", flat=True)
            .first()
        )
        if expire_date:
            expires_in = max(0, int((expire_date - timezone.now()).total_seconds()))
    response = JsonResponse({"authenticated": True, "expires_in": expires_in})
    response["Cache-Control"] = "no-store"
    return response


@login_required
@require_http_methods(["GET", "POST"])
def user_invite(request):
    # Inviting someone creates an account: a user-management right.
    if not config.INVITE_ENABLED or not request.user.has_perm("chaotica_utils.manage_user"):
        return HttpResponseForbidden()
    data = {}
    data["form_is_valid"] = False
    if request.method == "POST":
        form = InviteUserForm(request.POST)
        if form.is_valid():
            invite = form.save(commit=False)
            invite.invited_by = request.user
            invite.save()
            invite.send_email()
            data["form_is_valid"] = True
    else:
        form = InviteUserForm()

    context = {"form": form}
    data["html_form"] = loader.render_to_string(
        "modals/user_invite.html", context, request=request
    )
    return JsonResponse(data)


@login_not_required
@require_http_methods(["POST", "GET"])
def signup(request, invite_id=None):
    invite = None
    if request.user.is_authenticated:
        return redirect("home")
    else:
        new_install = User.objects.all().count() <= 1
        # Ok, despite everything, if it's a new install... lets go!
        if new_install:
            if request.method == "POST":
                form = ChaoticaUserForm(request.POST)
            else:
                form = ChaoticaUserForm()
        else:
            if (
                invite_id
                and is_valid_uuid(invite_id)
                and UserInvitation.objects.filter(invite_id=invite_id).exists()
            ):
                # Valid invite
                invite = get_object_or_404(UserInvitation, invite_id=invite_id)
                if invite.accepted:
                    # Already accepted - rendor an error page
                    context = {}
                    template = loader.get_template("errors/invite_used.html")
                    return HttpResponse(template.render(context, request))
                elif invite.is_expired():
                    # Already accepted - rendor an error page
                    context = {}
                    template = loader.get_template("errors/invite_expired.html")
                    return HttpResponse(template.render(context, request))
                else:
                    if request.method == "POST":
                        form = ChaoticaUserForm(request.POST, invite=invite)
                    else:
                        form = ChaoticaUserForm(invite=invite)
            else:
                # Invalid invite (non existant or invalid - doesn't matter for our purpose)
                if config.REGISTRATION_ENABLED:
                    if request.method == "POST":
                        form = ChaoticaUserForm(request.POST)
                    else:
                        form = ChaoticaUserForm()
                else:
                    # Return registration disabled error
                    context = {}
                    template = loader.get_template("errors/registration_disabled.html")
                    return HttpResponse(template.render(context, request))

        if request.method == "POST" and form.is_valid():
            form.save()
            if invite:
                invite.accepted = True
                invite.save()
            email = form.cleaned_data.get("email")
            raw_password = form.cleaned_data.get("password1")
            user = authenticate(email=email, password=raw_password)
            login(request, user, backend="django.contrib.auth.backends.ModelBackend")
            return redirect("home")

        return render(request, "signup.html", {"form": form})
