from django.contrib.auth.decorators import login_not_required
from django.urls import reverse_lazy, reverse
from django.conf import settings as django_settings
from django.template import loader
from django.utils import timezone
from django.http import (
    HttpResponseForbidden,
    JsonResponse,
    HttpResponse,
    HttpResponseRedirect,
    StreamingHttpResponse,
)
from django.contrib.auth.mixins import LoginRequiredMixin, UserPassesTestMixin
import json, os, random, csv

from notifications.models.main import Notification
from ..forms.common import (
    ImportSiteDataForm,
    EditProfileForm,
    CustomConfigForm,
    DatabaseRestoreForm,
    MediaRestoreForm,
)
from ..mixins import PrefetchRelatedMixin
from ..enums import GlobalRoles
from ..models import User, Note, Quote, Group, AuditEvent
from ..utils import group_permissions
from django.contrib.auth.models import Permission
from django.views.generic import TemplateView
from django.contrib.auth.decorators import login_required
from django.contrib.admin.views.decorators import staff_member_required
from django.views import View
from chaotica_utils.decorators import permission_required_or_403
from django.views.generic.list import ListView
from django.contrib import messages
from django.views.decorators.http import require_http_methods
from django.shortcuts import get_object_or_404
from constance import config
from constance.utils import get_values
from django.views.decorators.http import (
    require_http_methods,
    require_safe,
)
from datetime import datetime, timedelta


def page_defaults(request):
    context = {}
    context["config"] = config

    context["DJANGO_ENV"] = django_settings.DJANGO_ENV
    context["DJANGO_VERSION"] = django_settings.DJANGO_VERSION

    quote = Quote.objects.filter(enabled=True).order_by("?").first()
    if quote:
        context["quote"] = quote

    context["DEMO_ENV"] = django_settings.DEMO_ENV
    context["DEMO_USER"] = django_settings.DEMO_USER
    context["DEMO_PASS"] = django_settings.DEMO_PASS
    # Calculate how long till reset
    now = timezone.now()

    reset_time = datetime.strptime(django_settings.DEMO_RESET_TIME, "%H:%M").time()

    # Create next reset datetime in the current timezone
    next_reset = timezone.datetime.combine(
        now.date(), reset_time, tzinfo=timezone.get_current_timezone()
    )

    # If we've already passed the reset time today, get tomorrow's
    if now.time() >= reset_time:
        next_reset += timedelta(days=1)

    # Calculate time remaining in seconds
    context["DEMO_TIME_REMAINING"] = next_reset

    # Figure out if it's our birthday!
    if (
        django_settings.CHAOTICA_BIRTHDAY.month == now.today().month
        and django_settings.CHAOTICA_BIRTHDAY.day == now.today().day
    ):
        context["IS_APP_BIRTHDAY"] = True
        context["CHAOTICA_BIRTHDAY_YEARS_OLD"] = (
            now.today().year - django_settings.CHAOTICA_BIRTHDAY.year
        )

    # Lets add prompts/messages if we need to...
    # Prompt for skills review...
    if request.user.is_authenticated:
        if request.user.skills_last_updated():
            days_since_updated = (timezone.now() - request.user.skills_last_updated()).days
            if days_since_updated > config.SKILLS_REVIEW_DAYS:
                messages.info(
                    request=request,
                    message="It's time to review your skills! Please visit your Profile page",
                )
        else:
            messages.info(
                request=request,
                message="Make sure you remember to populate your skills! Please visit your Profile page",
            )

    if request.user.is_authenticated and request.user.profile_last_updated:
        days_since_profile_updated = (
            timezone.now().date() - request.user.profile_last_updated
        ).days
        if days_since_profile_updated > config.PROFILE_REVIEW_DAYS:
            messages.info(
                request=request,
                message="It's time to review your profile! Please visit your Profile page",
            )
    return context


@login_not_required
@require_safe
def maintenance(request):
    """
    Displays a maintenance page if we're in maintenance mode

    Args:
        request (Request): A request object

    Returns:
        HttpResponseRedirect, HttpResponse: Either the page or a redirect to home
    """
    if not config.MAINTENANCE_MODE:
        return HttpResponseRedirect(reverse("home"))
    template = loader.get_template("maintenance.html")
    context = {}
    return HttpResponse(template.render(context, request))


@staff_member_required
@require_http_methods(["POST", "GET"])
def map_view(request):
    context = {}
    active_users = User.objects.filter(is_active=True).select_related("city")
    context = {
        "active_users": active_users,
    }
    template = loader.get_template("map_view.html")
    context = {**context, **page_defaults(request)}
    return HttpResponse(template.render(context, request))


@permission_required_or_403("chaotica_utils.manage_site_settings")
@require_http_methods(["GET", "POST"])
def app_settings(request):
    context = {}
    if request.method == "POST":
        settings_form = CustomConfigForm(initial=get_values())

        for key in settings_form.fields:
            value = request.POST.get(key)
            if key != "version" and key in settings_form.fields:
                field = settings_form.fields[key]
                clean_value = field.clean(field.to_python(value))
                setattr(config, key, clean_value)

        return HttpResponseRedirect(reverse("app_settings"))
    else:
        # Send the modal
        settings_form = CustomConfigForm(initial=get_values())
        import_form = ImportSiteDataForm()
        dbrestore_form = DatabaseRestoreForm()
        mediarestore_form = MediaRestoreForm()

    # Get or create API key for the user (if they have permissions)
    api_key = None
    api_key_last_used = None
    if request.user.is_superuser or request.user.is_staff:
        from ..models import HealthCheckAPIKey

        api_key_obj = HealthCheckAPIKey.get_or_create_for_user(request.user)
        api_key = str(api_key_obj.key)
        api_key_last_used = api_key_obj.last_used

    from .connected_apps import connected_apps

    context = {
        "connected_apps": connected_apps(),
        "settings_form": settings_form,
        "import_form": import_form,
        "dbrestore_form": dbrestore_form,
        "mediarestore_form": mediarestore_form,
        "api_key": api_key,
        "api_key_last_used": api_key_last_used,
    }
    template = loader.get_template("app_settings.html")
    context = {**context, **page_defaults(request)}
    return HttpResponse(template.render(context, request))


@permission_required_or_403("chaotica_utils.manage_site_settings")
@require_http_methods(["GET", "POST"])
def settings_import_data(request):
    data = {}
    data["form_is_valid"] = False
    job_output = ""

    if request.method == "POST":
        form = ImportSiteDataForm(request.POST, request.FILES)
        if form.is_valid():
            files = request.FILES.getlist("importFiles")
            if form.cleaned_data["importType"] == "SmartSheetCSVImporter":
                from ..impex.importers.smartsheets import SmartSheetCSVImporter

                importer = SmartSheetCSVImporter()
                job_output = importer.import_data(request, files)
            elif form.cleaned_data["importType"] == "ResourceManagerUserImporter":
                from ..impex.importers.resourcemanager_users import (
                    ResourceManagerUserImporter,
                )

                importer = ResourceManagerUserImporter()
                job_output = importer.import_data(request, files)
            elif form.cleaned_data["importType"] == "ResourceManagerProjectImporter":
                from ..impex.importers.resourcemanager_projects import (
                    ResourceManagerProjectImporter,
                )

                importer = ResourceManagerProjectImporter()
                job_output = importer.import_data(request, files)
            elif form.cleaned_data["importType"] == "CSVUserImporter":
                from ..impex.importers.csv_users import CSVUserImporter

                importer = CSVUserImporter()
                job_output = importer.import_data(request, files)

            data["form_is_valid"] = True
    else:
        form = ImportSiteDataForm()

    context = {
        "import_form": form,
        "job_output": job_output,
    }
    context = {**context, **page_defaults(request)}
    template = loader.get_template("forms/import_data_form.html")
    # data['html_form'] = loader.render_to_string("forms/import_data_form.html",
    #                                             context,
    #                                             request=request)
    # return JsonResponse(data)
    return HttpResponse(template.render(context, request))


@login_required
@require_http_methods(["GET", "POST"])
def settings_export_data(request):
    return HttpResponseForbidden()
    data = {}
    data["form_is_valid"] = False
    if request.method == "POST":
        form = EditProfileForm(request.POST, request.FILES, instance=request.user)
        if form.is_valid():
            obj = form.save()
            obj.profile_last_updated = timezone.now().today()
            obj.save()
            data["form_is_valid"] = True
            data["changed_data"] = form.changed_data
    else:
        form = EditProfileForm(instance=request.user)

    context = {"profileForm": form}
    data["html_form"] = loader.render_to_string(
        "partials/profile/basic_profile_form.html", context, request=request
    )
    return JsonResponse(data)


@permission_required_or_403("chaotica_utils.manage_user")
@require_http_methods(["GET"])
def csv_template_users(request):
    from ..impex.importers.csv_users import CSVUserImporter

    response = HttpResponse(content_type="text/csv")
    response["Content-Disposition"] = 'attachment; filename="chaotica_users.csv"'
    writer = csv.writer(response, delimiter=",")
    writer.writerow(CSVUserImporter.allowed_fields)
    return response


class ChaoticaBaseView(LoginRequiredMixin, View):
    """Base view to enforce everything else"""

    def form_invalid(self, form):
        response = super().form_invalid(form)
        if self.request.accepts("text/html"):
            return response
        else:
            return JsonResponse(form.errors, status=400)

    def form_valid(self, form):
        # We make sure to call the parent's form_valid() method because
        # it might do some processing (in the case of CreateView, it will
        # call form.save() for example).
        response = super().form_valid(form)
        if self.request.accepts("text/html"):
            return response
        else:
            data = {
                "pk": self.object.pk,
            }
        return JsonResponse(data)

    def get_context_data(self, *args, **kwargs):
        context = super(ChaoticaBaseView, self).get_context_data(*args, **kwargs)
        context = {**context, **page_defaults(self.request)}
        return context


class SafeDeleteSuccessUrlMixin:
    """Make an explicit ``success_url`` authoritative for a delete view.

    The per-model ``*BaseView.get_success_url`` implementations return the
    object's *detail* page when a slug/pk is in the URL — correct for
    create/update, but for a delete it redirects to the just-deleted object and
    404s. Because those base methods ignore ``success_url``, mix this in (before
    the base view) so a delete view's ``success_url`` (typically the list) wins.
    Falls back to the base ``get_success_url`` when none is set (e.g. views that
    intentionally redirect to a surviving parent).
    """

    def get_success_url(self):
        if getattr(self, "success_url", None):
            return str(self.success_url)
        return super().get_success_url()


class ProtectedDeleteMixin(SafeDeleteSuccessUrlMixin):
    """Turn a ``ProtectedError`` into a friendly message + redirect.

    A bare ``DeleteView`` on a model referenced by ``on_delete=PROTECT`` FKs
    raises an unhandled ``ProtectedError`` (HTTP 500) when the object is still
    in use. Mix this in (before ``DeleteView`` in the bases) so the user gets a
    clear "still in use" message and is sent back to the success URL instead.
    """

    protected_error_message = None

    def form_valid(self, form):
        from django.db.models import ProtectedError

        try:
            return super().form_valid(form)
        except ProtectedError:
            messages.error(self.request, self.get_protected_error_message())
            return HttpResponseRedirect(self.get_success_url())

    def get_protected_error_message(self):
        if self.protected_error_message:
            return self.protected_error_message
        obj = getattr(self, "object", None)
        name = str(obj) if obj else "This item"
        return (
            f"{name} can't be deleted because other records still reference it. "
            "Remove or reassign those first."
        )


class SoftDeleteViewMixin(SafeDeleteSuccessUrlMixin):
    """Make a ``DeleteView`` soft-delete instead of removing the row.

    Sets ``is_deleted`` (via ``SoftDeleteModel.soft_delete``) rather than issuing
    a DB delete, so the object drops out of default querysets/lists while its
    dependent records (jobs, phases, timeslots, history) survive. Requires the
    target model to inherit ``SoftDeleteModel`` and the view to provide a
    ``success_url`` (the list) — inherited ``SafeDeleteSuccessUrlMixin`` makes
    it win over the base view's detail-page ``get_success_url``.
    """

    def form_valid(self, form):
        self.object.soft_delete(user=getattr(self.request, "user", None))
        messages.success(
            self.request, f"{self.object} deleted. It can be restored by an administrator."
        )
        return HttpResponseRedirect(self.get_success_url())


class ChaoticaBaseGlobalRoleView(ChaoticaBaseView, UserPassesTestMixin):

    role_required = None

    def test_func(self):
        if self.role_required:
            if self.role_required == "*":
                return self.request.user.groups.filter().exists()
            else:
                return self.request.user.groups.filter(
                    name=django_settings.GLOBAL_GROUP_PREFIX
                    + GlobalRoles.CHOICES[self.role_required][1]
                ).exists()
        else:
            return False


class ChaoticaBaseAdminView(ChaoticaBaseView, UserPassesTestMixin):

    def test_func(self):
        # Check if the user is in the global admin group
        return self.request.user.groups.filter(
            name=django_settings.GLOBAL_GROUP_PREFIX
            + GlobalRoles.CHOICES[GlobalRoles.ADMIN][1]
        )


def build_permission_matrix(columns):
    """Build a role/permission matrix for the visibility views.

    ``columns`` is a list of ``(label, colour, permissions)`` tuples where
    ``permissions`` is an iterable of Django ``Permission`` objects. Returns a
    dict with ``columns`` (metadata) and ``groups`` (an ``OrderedDict`` keyed by
    ``app · model`` mapping to rows). Each row is
    ``{"codename", "name", "cells": [bool, ...]}`` where the booleans line up
    with ``columns``.
    """
    # Evaluate each column's perms once.
    columns = [(label, colour, list(perms)) for (label, colour, perms) in columns]
    col_meta = [{"label": label, "colour": colour} for (label, colour, _) in columns]
    col_sets = [set(p.codename for p in perms) for (_, _, perms) in columns]

    pks = set()
    for _, _, perms in columns:
        pks.update(p.pk for p in perms)

    grouped = group_permissions(Permission.objects.filter(pk__in=pks))

    from collections import OrderedDict

    rows_by_group = OrderedDict()
    for group_key, perm_list in grouped.items():
        rows = []
        for perm in perm_list:
            cells = [perm["codename"] in col_set for col_set in col_sets]
            rows.append(
                {"codename": perm["codename"], "name": perm["name"], "cells": cells}
            )
        rows_by_group[group_key] = rows

    return {"columns": col_meta, "groups": rows_by_group}


class PermissionsMatrixView(ChaoticaBaseAdminView, TemplateView):
    """Read-only, admin-only reference of which permissions each role grants.

    Derives from live state (Django ``Group.permissions`` and the DB-backed
    ``OrganisationalUnitRole.permissions``) so it also surfaces any drift from
    the ``enums.py`` seeders.
    """

    template_name = "permissions_matrix.html"

    def get_context_data(self, **kwargs):
        from jobtracker.models import OrganisationalUnitRole

        context = super().get_context_data(**kwargs)

        # --- Global roles (Django groups prefixed with GLOBAL_GROUP_PREFIX) ---
        prefix = django_settings.GLOBAL_GROUP_PREFIX
        global_groups = Group.objects.filter(name__startswith=prefix).prefetch_related(
            "permissions", "permissions__content_type"
        )
        # Order by the underlying GlobalRoles int so columns read Admin..User.
        global_groups = sorted(
            global_groups,
            key=lambda g: (
                g.getGlobalRoleINT() if g.getGlobalRoleINT() is not None else 999
            ),
        )
        global_columns = []
        for grp in global_groups:
            role_int = grp.getGlobalRoleINT()
            label = (
                GlobalRoles.CHOICES[role_int][1] if role_int is not None else grp.name
            )
            global_columns.append(
                (label, grp.role_bs_colour() or "secondary", grp.permissions.all())
            )
        context["global_matrix"] = build_permission_matrix(global_columns)

        # --- Unit roles (DB-backed OrganisationalUnitRole) ---
        unit_roles = OrganisationalUnitRole.objects.prefetch_related(
            "permissions", "permissions__content_type"
        ).all()
        unit_columns = [
            (role.name, role.bs_colour or "info", role.permissions.all())
            for role in unit_roles
        ]
        context["unit_matrix"] = build_permission_matrix(unit_columns)

        return context


def log_system_activity(ref_obj, msg, author=None, *, category=None, verb=None):
    """Record a system activity event against ``ref_obj``.

    System activity now lives in the central AuditEvent trail (user-authored
    comments still use the Note model, unaffected). When ``author`` is None the
    writer falls back to the request thread-local, improving attribution for the
    many call sites that omit it. Returns the AuditEvent (whose ``.content`` /
    ``.author`` / ``.create_date`` compat properties keep legacy callers happy),
    or None if the write failed.

    ``category``/``verb`` are optional overrides: callers that know the event's
    domain (e.g. scheduler mutations) can file it under the right
    :class:`AuditCategory`/:class:`AuditVerb` so the Activity Log's category
    filter finds it. Left unset, ``record_audit`` applies its defaults
    (GENERAL / OTHER), preserving behaviour for every existing call site.
    """
    from ..audit import record_audit, UNSET
    from ..models import AuditVerb

    return record_audit(
        ref_obj,
        verb or AuditVerb.OTHER,
        message=msg,
        actor=author if author is not None else UNSET,
        category=category,
    )


# Shown on the sign-in card.
@login_not_required
@require_safe
def get_quote(request):
    lines = json.load(
        open(
            os.path.join(
                django_settings.BASE_DIR, "chaotica_utils/templates/quotes.json"
            )
        )
    )
    random_index = random.randint(0, len(lines) - 1)
    return JsonResponse(lines[random_index])


class NoteBaseView(ChaoticaBaseGlobalRoleView):
    model = AuditEvent
    success_url = reverse_lazy("view_activity")
    role_required = GlobalRoles.ADMIN


class NoteListView(NoteBaseView, ListView):
    """Site-wide activity feed (ADMIN only).

    The table itself loads server-side over AJAX (see the ``auditevent`` API), so
    the page only needs to render the filter controls and an empty table shell.
    """

    template_name = "chaotica_utils/note_list.html"
    context_object_name = "events"

    def get_queryset(self):
        # Rows come from the AJAX endpoint; the page renders no rows itself.
        return AuditEvent.objects.none()

    def get_context_data(self, **kwargs):
        from django.contrib.contenttypes.models import ContentType
        from ..models import AuditCategory, AuditVerb, AuditSource, AuditSeverity

        context = super().get_context_data(**kwargs)
        context["categories"] = AuditCategory.choices
        context["verbs"] = AuditVerb.choices
        context["sources"] = AuditSource.choices
        context["severities"] = AuditSeverity.choices
        context["content_types"] = ContentType.objects.order_by("app_label", "model")
        return context


def _audit_csv_rows(queryset):
    """Yield CSV rows (as lists) for the audit export, streaming."""
    header = [
        "timestamp",
        "category",
        "action",
        "actor",
        "source",
        "severity",
        "target_type",
        "target",
        "message",
        "changes",
    ]
    yield header
    for e in queryset.select_related("actor", "target_content_type").iterator(
        chunk_size=1000
    ):
        yield [
            e.timestamp.isoformat(),
            e.get_category_display(),
            e.get_verb_display(),
            e.actor_repr or (str(e.actor) if e.actor_id else "SYSTEM"),
            e.get_source_display(),
            e.get_severity_display(),
            str(e.target_content_type) if e.target_content_type_id else "",
            e.target_repr or "",
            e.message or "",
            json.dumps(e.changes) if e.changes else "",
        ]


class _Echo:
    def write(self, value):
        return value


@login_required
def export_activity_csv(request):
    """Stream the filtered Activity Log as CSV (ADMIN only)."""
    from ..audit import user_is_global_admin, apply_audit_filters

    if not user_is_global_admin(request.user):
        return HttpResponseForbidden()

    qs = apply_audit_filters(AuditEvent.objects.all(), request.GET)
    search = request.GET.get("search")
    if search:
        qs = qs.filter(message__icontains=search)
    qs = qs.order_by("-timestamp")

    writer = csv.writer(_Echo())
    response = StreamingHttpResponse(
        (writer.writerow(row) for row in _audit_csv_rows(qs)),
        content_type="text/csv",
    )
    stamp = timezone.now().strftime("%Y%m%d_%H%M%S")
    response["Content-Disposition"] = f'attachment; filename="activity_log_{stamp}.csv"'
    return response


@login_required
@require_http_methods(["POST"])
def regenerate_health_api_key(request):
    """Regenerate health check API key for the requesting user"""
    if not (request.user.is_superuser or request.user.is_staff):
        return JsonResponse({"error": "Insufficient permissions"}, status=403)

    try:
        from ..models import HealthCheckAPIKey

        api_key = HealthCheckAPIKey.get_or_create_for_user(request.user)
        new_key = api_key.regenerate_key()

        from ..audit import record_audit
        from ..models import AuditVerb, AuditCategory

        record_audit(
            request.user,
            AuditVerb.TOKEN_ISSUED,
            message="Health check API key regenerated",
            category=AuditCategory.AUTH,
            request=request,
        )

        return JsonResponse({"success": True, "new_key": str(new_key)})
    except Exception as e:
        return JsonResponse({"success": False, "error": str(e)}, status=500)
