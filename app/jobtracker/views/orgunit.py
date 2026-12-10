from chaotica_utils.mixins import ObjectActivityMixin
from ..selectors.orgunits import (
    consultant_utilisation_4wk,
    unit_member_rows,
    utilisation_pct,
)
from django.shortcuts import get_object_or_404, redirect
from django.http import HttpResponseBadRequest, JsonResponse, HttpResponse
from django.template import loader
from django.urls import reverse
from django.db import transaction
from django.core.exceptions import PermissionDenied
from django.views.decorators.http import require_http_methods
from django.conf import settings
import csv, functools, io, re
from django.views.generic.list import ListView
from django.views.generic.detail import DetailView
from django.views.generic.edit import CreateView, UpdateView, DeleteView
from django.urls import reverse_lazy
from django.db.models import Count, Prefetch, Q
from django.contrib.auth.decorators import login_required
from chaotica_utils.views import ChaoticaBaseView, SoftDeleteViewMixin
from notifications.utils import AppNotification, send_notifications
from notifications.enums import NotificationTypes
from chaotica_utils.models import User, Group
from ..models import (
    OrganisationalUnit,
    OrganisationalUnitMember,
    OrganisationalUnitRole,
    OrganisationalUnitSupportTemplateMember,
    SupportProfile,
    Job,
    Phase,
    TimeSlot,
)
from ..enums import PhaseStatuses
from chaotica_utils.enums import UnitRoles
from chaotica_utils.utils import get_week, ext_reverse, group_permissions
from chaotica_utils.views import page_defaults
from ..decorators import unit_permission_required_or_403
from ..forms import (
    OrganisationalUnitForm,
    OrganisationalUnitMemberForm,
    OrganisationalUnitMemberRolesForm,
    PreloadUnitMemberForm,
    ImportUnitMembersForm,
    OrganisationalUnitFinanceSettingsForm,
    SupportTemplateMemberForm,
    SupportProfileForm,
)
from ..mixins import PrefetchRelatedMixin
import logging
from django.contrib import messages
from django.utils import timezone
import datetime, json
from chaotica_utils.decorators import permission_required_or_403
from chaotica_utils.mixins import (
    SecurePermissionRequiredMixin as PermissionRequiredMixin,
)
from qa_reviews.models import QAReview


logger = logging.getLogger(__name__)


# Any of these on a unit makes someone part of it for its stats (utilisation,
# member table). Roles like TQA / Scheduler don't carry view_organisationalunit
# but are still the unit's own people (P3).
UNIT_STATS_PERMS = {"view_organisationalunit", "can_view_jobs", "view_users_schedule"}


def can_view_unit_stats(user, unit):
    from guardian.shortcuts import get_perms

    return user.is_superuser or bool(UNIT_STATS_PERMS & set(get_perms(user, unit)))


def viewable_units(user):
    """The units ``user`` may open: every unit with the global
    ``view_organisationalunit``, else the ones they hold a unit permission
    from :data:`UNIT_STATS_PERMS` on (so a lead or member with no site role
    still finds their own unit)."""
    from guardian.shortcuts import get_objects_for_user

    if not user.is_authenticated:
        return OrganisationalUnit.objects.none()
    if user.is_superuser or user.has_perm("jobtracker.view_organisationalunit"):
        return OrganisationalUnit.objects.all()
    return get_objects_for_user(
        user,
        ["jobtracker." + p for p in sorted(UNIT_STATS_PERMS)],
        klass=OrganisationalUnit,
        any_perm=True,
        accept_global_perms=False,
    )


def can_view_any_unit(user):
    if user.is_authenticated and (
        user.is_superuser or user.has_perm("jobtracker.view_organisationalunit")
    ):
        return True  # no query: the global permission is enough
    return viewable_units(user).exists()


def unit_stats_gate(view_func):
    @functools.wraps(view_func)
    def wrapped(request, slug, *args, **kwargs):
        unit = get_object_or_404(OrganisationalUnit, slug=slug)
        if not can_view_unit_stats(request.user, unit):
            raise PermissionDenied
        return view_func(request, slug, *args, **kwargs)

    return wrapped


class OrganisationalUnitBaseView(ChaoticaBaseView):
    model = OrganisationalUnit
    fields = "__all__"
    accept_global_perms = True
    return_403 = True

    def get_success_url(self):
        if "slug" in self.kwargs:
            slug = self.kwargs["slug"]
            return reverse_lazy("organisationalunit_detail", kwargs={"slug": slug})
        else:
            return reverse_lazy("organisationalunit_list")


class OrganisationalUnitListView(
    PrefetchRelatedMixin, OrganisationalUnitBaseView, ListView
):
    """Every unit for people with the global ``view_organisationalunit``;
    otherwise the units they hold a unit permission on (their own)."""

    prefetch_related = ["leads"]

    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated and not can_view_any_unit(request.user):
            raise PermissionDenied
        return super().dispatch(request, *args, **kwargs)

    def get_queryset(self):
        return (
            self._annotated()
            .filter(pk__in=viewable_units(self.request.user).values("pk"))
            .select_related("category")
        )

    def _annotated(self):
        # Same "active member" rule as OrganisationalUnit.get_activeMembers.
        active = Q(members__left_date__isnull=True, members__member__is_active=True)
        return (
            super()
            .get_queryset()
            .annotate(
                active_member_count=Count(
                    "members__member", filter=active, distinct=True
                ),
                job_count=Count("jobs", distinct=True),
            )
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["my_unit_ids"] = set(
            self.request.user.unit_memberships.filter(left_date__isnull=True)
            .values_list("unit_id", flat=True)
        )
        # Grouped by category (in category order), uncategorised last; empty
        # categories are listed too, so they can be found and filled.
        from ..models import UnitCategory

        by_category = {}
        for unit in context["object_list"]:
            by_category.setdefault(unit.category_id, []).append(unit)
        groups = [
            {"category": cat, "units": by_category.get(cat.pk, [])}
            for cat in UnitCategory.objects.all()
        ]
        if by_category.get(None):
            groups.append({"category": None, "units": by_category[None]})
        if not self.request.user.has_perm("jobtracker.view_organisationalunit"):
            # Someone seeing only their own units doesn't need the empty ones.
            groups = [g for g in groups if g["units"]]
        context["unit_groups"] = groups
        context["unit_count"] = len(context["object_list"])
        return context


class OrganisationalUnitDetailView(
    ObjectActivityMixin,
    PrefetchRelatedMixin,
    OrganisationalUnitBaseView,
    DetailView,
):
    """Open to anyone who may view the unit (see :func:`viewable_units`)."""

    prefetch_related = []

    def get_queryset(self):
        return (
            super()
            .get_queryset()
            .filter(pk__in=viewable_units(self.request.user).values("pk"))
            .prefetch_related("leads")
        )

    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated:
            unit = get_object_or_404(OrganisationalUnit, slug=kwargs.get("slug"))
            if not viewable_units(request.user).filter(pk=unit.pk).exists():
                raise PermissionDenied
        return super().dispatch(request, *args, **kwargs)

    def get_object(self, queryset=None):
        # Cache to avoid re-evaluating queryset + prefetches on every call
        # (guardian check_permissions, DetailView.get, and get_context_data all call this)
        if not hasattr(self, "_cached_object"):
            self._cached_object = super().get_object(queryset)
        return self._cached_object

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        unit = self.object

        # Evaluate memberships once with proper prefetches. Deactivated members
        # are included so the team table can offer a "show deactivated" toggle;
        # they're flagged (below) and hidden by default client-side.
        memberships, _util_pct = unit_member_rows(unit)
        context["active_memberships"] = memberships
        # People who left the unit, for the "Show former members" list (and
        # its Rejoin action).
        context["former_memberships"] = list(unit.get_formerMemberships())

        # Phases "in flight" for the header at-a-glance tile (single COUNT)
        context["phases_in_flight_count"] = Phase.objects.filter(
            job__unit=unit,
            status__in=[PhaseStatuses.IN_PROGRESS] + PhaseStatuses.QA_STATUSES,
        ).count()

        context["active_member_count"] = sum(
            1 for ms in memberships if not ms.is_deactivated
        )

        # Add QA review data for users with permission
        if self.request.user.has_perm("can_view_all_reviews", unit):
            # In progress reviews for this unit
            context["in_progress_reviews"] = list(
                QAReview.objects.filter(
                    phase__job__unit=unit, status__in=["started", "in_progress"]
                )
                .select_related("phase", "reviewer", "reviewed_user", "phase__job")
                .order_by("-started_at")
            )

            # Recent completed reviews (last 30 days)
            thirty_days_ago = timezone.now() - datetime.timedelta(days=30)
            context["recent_reviews"] = list(
                QAReview.objects.filter(
                    phase__job__unit=unit,
                    status="completed",
                    completed_at__gte=thirty_days_ago,
                )
                .select_related("phase", "reviewer", "reviewed_user", "phase__job")
                .order_by("-completed_at")[:10]
            )

        # Roles & permissions grid - visible to those who can manage members
        # of this unit. Read-only.
        can_view_roles = self.request.user.has_perm("manage_members", unit)
        context["can_view_unit_permissions"] = can_view_roles
        context["can_view_unit_stats"] = can_view_unit_stats(self.request.user, unit)
        if can_view_roles:
            roles = list(
                OrganisationalUnitRole.objects.prefetch_related(
                    "permissions", "permissions__content_type"
                )
            )
            rows = []
            for ms in context["active_memberships"]:
                held_ids = {r.pk for r in ms.roles.all()}
                rows.append(
                    {
                        "member": ms.member,
                        "cells": [role.pk in held_ids for role in roles],
                    }
                )
            context["role_grid"] = {"roles": roles, "rows": rows}
            context["role_legend"] = [
                {"role": role, "permissions": group_permissions(role.permissions.all())}
                for role in roles
            ]

        # Finance tab — support template, LCRs and settings. Gated on the
        # dedicated finance permission; the tab and all its data are only built
        # for users who can see loaded cost rates.
        can_view_loaded_costs = self.request.user.has_perm(
            "jobtracker.can_view_loaded_costs", unit
        )
        context["can_view_loaded_costs"] = can_view_loaded_costs
        if can_view_loaded_costs:
            context["support_profiles"] = list(
                unit.support_profiles.prefetch_related(
                    Prefetch(
                        "members",
                        queryset=OrganisationalUnitSupportTemplateMember.objects.select_related(
                            "user"
                        ),
                    )
                )
            )

        return context


@login_required
@unit_stats_gate
def orgunit_stats_partial(request, slug):
    from .helpers import _stats_range

    unit = get_object_or_404(OrganisationalUnit, slug=slug)
    start_date, end_date, range_ctx = _stats_range(request)
    context = {
        "start_date": start_date,
        "end_date": end_date,
        "partial_url": reverse("orgunit_stats_partial", kwargs={"slug": unit.slug}),
        **range_ctx,
    }

    include_financials = request.user.has_perm("jobtracker.can_view_loaded_costs", unit)
    context["can_view_financials"] = include_financials
    context["stats"] = unit.get_stats(
        context["start_date"],
        context["end_date"],
        include_financials=include_financials,
    )
    context["stats_json"] = json.dumps(context["stats"], indent=4, default=str)
    context["organisationalunit"] = unit

    # Membership rows + a util lookup so the member table can reuse the shared
    # user_table_display partial without recomputing anything. Utilisation is
    # consultants-only, so the table lists just those members.
    context["member_util_map"] = {
        row["user_id"]: row for row in context["stats"]["member_utilisation"]
    }
    context["active_memberships"] = [
        ms
        for ms in unit.get_activeMemberships()
        if ms.member_id in context["member_util_map"]
    ]

    html = loader.render_to_string(
        "partials/unit/unit_stats.html", context, request=request
    )
    return JsonResponse({"html": html, "stats_json": context["stats_json"]})


@login_required
@unit_stats_gate
def orgunit_header_stats_partial(request, slug):
    """Lightweight JSON endpoint for the header 'Team utilisation' tile.

    Utilisation is pandas-heavy, so the tile is populated asynchronously rather
    than blocking the detail page. Mirrors the totals math in
    ``get_upcoming_availability`` for the coming four weeks.
    """
    unit = get_object_or_404(OrganisationalUnit, slug=slug)
    # Consultants only — the only members who get booked onto delivery.
    return JsonResponse(
        {"utilisation_4wk": utilisation_pct(consultant_utilisation_4wk(unit))}
    )


@login_required
@permission_required_or_403(
    "jobtracker.can_view_jobs",
    (OrganisationalUnit, "slug", "slug"),
)
def orgunit_jobs_partial(request, slug):
    unit = get_object_or_404(OrganisationalUnit, slug=slug)
    from ..job_visibility import visible_jobs

    # The one job rule: no deleted jobs, nor restricted clients' jobs for
    # the uninvolved.
    job_list = list(
        visible_jobs(request.user, unit.jobs.all())
        .annotate(phase_count=Count("phases"))
        .select_related("client")
    )
    html = loader.render_to_string(
        "partials/job/job_table_compact.html",
        {
            "job_list": job_list,
            "table_id": "unitJobsTable",
            "empty_text": "No jobs in this unit yet.",
        },
        request=request,
    )
    return JsonResponse({"html": html})


KANBAN_COLUMNS = [
    {
        "title": "Scoping",
        "underline": "secondary",
        "statuses": [PhaseStatuses.DRAFT, PhaseStatuses.PENDING_SCHED],
    },
    {
        "title": "Scheduling",
        "underline": "warning",
        "statuses": [
            PhaseStatuses.SCHEDULED_TENTATIVE,
            PhaseStatuses.SCHEDULED_CONFIRMED,
        ],
    },
    {
        "title": "Pre-Delivery",
        "underline": "primary",
        "statuses": [
            PhaseStatuses.PRE_CHECKS,
            PhaseStatuses.CLIENT_NOT_READY,
            PhaseStatuses.READY_TO_BEGIN,
        ],
    },
    {
        "title": "In Progress",
        "underline": "danger",
        "statuses": [PhaseStatuses.IN_PROGRESS],
    },
    {
        "title": "QA",
        "underline": "info",
        "statuses": [
            PhaseStatuses.PENDING_TQA,
            PhaseStatuses.QA_TECH,
            PhaseStatuses.QA_TECH_AUTHOR_UPDATES,
            PhaseStatuses.PENDING_PQA,
            PhaseStatuses.QA_PRES,
            PhaseStatuses.QA_PRES_AUTHOR_UPDATES,
        ],
    },
    {
        "title": "Completed",
        "underline": "success",
        "statuses": [PhaseStatuses.COMPLETED],
    },
    {
        "title": "Delivered",
        "underline": "success",
        "statuses": [PhaseStatuses.DELIVERED],
    },
]

KANBAN_EXCLUDED_STATUSES = [
    PhaseStatuses.CANCELLED,
    PhaseStatuses.POSTPONED,
    PhaseStatuses.DELETED,
    PhaseStatuses.ARCHIVED,
]


@login_required
@permission_required_or_403(
    "jobtracker.can_view_jobs",
    (OrganisationalUnit, "slug", "slug"),
)
def orgunit_board_partial(request, slug):
    unit = get_object_or_404(OrganisationalUnit, slug=slug)
    # The two terminal columns (Delivered / Completed) are bounded to the last
    # 30 days so they don't grow unbounded. We filter in the DB so ancient
    # delivered/completed phases are never loaded at all.
    from django.db.models import Q

    cutoff = timezone.now() - datetime.timedelta(days=30)
    from ..job_visibility import visible_phases

    phases = list(
        visible_phases(request.user, Phase.objects.filter(job__unit=unit))
        .exclude(status__in=KANBAN_EXCLUDED_STATUSES)
        .exclude(Q(status=PhaseStatuses.DELIVERED) & Q(actual_delivery_date__lt=cutoff))
        .exclude(
            Q(status=PhaseStatuses.COMPLETED) & Q(actual_completed_date__lt=cutoff)
        )
        .select_related("job", "job__client", "service", "project_lead")
        .order_by("status", "_start_date")
    )

    status_to_phases = {}
    for phase in phases:
        status_to_phases.setdefault(phase.status, []).append(phase)

    columns = []
    for col_def in KANBAN_COLUMNS:
        col_phases = []
        for s in col_def["statuses"]:
            col_phases.extend(status_to_phases.get(s, []))
        columns.append(
            {
                "title": col_def["title"],
                "underline": col_def["underline"],
                "phases": col_phases,
                "count": len(col_phases),
                # Delivered/Completed are bounded to the last 30 days
                "bounded_recent": PhaseStatuses.DELIVERED in col_def["statuses"]
                or PhaseStatuses.COMPLETED in col_def["statuses"],
            }
        )

    html = loader.render_to_string(
        "partials/unit/unit_board.html",
        {"columns": columns},
        request=request,
    )
    return JsonResponse({"html": html})


class OrganisationalUnitDeleteView(
    SoftDeleteViewMixin, PermissionRequiredMixin, OrganisationalUnitBaseView, DeleteView
):
    permission_required = "jobtracker.delete_organisationalunit"
    success_url = reverse_lazy("organisationalunit_list")


class OrganisationalUnitFormKwargsMixin:
    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["user"] = self.request.user
        return kwargs


class OrganisationalUnitUpdateView(
    OrganisationalUnitFormKwargsMixin,
    PermissionRequiredMixin,
    OrganisationalUnitBaseView,
    UpdateView,
):
    permission_required = "jobtracker.change_organisationalunit"
    form_class = OrganisationalUnitForm
    fields = None


class OrganisationalUnitCreateView(
    OrganisationalUnitFormKwargsMixin,
    PermissionRequiredMixin,
    OrganisationalUnitBaseView,
    CreateView,
):
    permission_required = "jobtracker.add_organisationalunit"
    permission_object = OrganisationalUnit
    form_class = OrganisationalUnitForm
    fields = None

    def form_valid(self, form):
        super_response = super(OrganisationalUnitCreateView, self).form_valid(form)
        org_unit = self.object
        # Leads are granted manager access centrally (the leads m2m_changed
        # signal / ensure_lead_memberships); call it explicitly here too so
        # creation is self-contained regardless of signal ordering.
        org_unit.ensure_lead_memberships()
        # Also make the creator a manager in case they aren't a named lead.
        if self.request.user not in org_unit.leads.all():
            management_role = OrganisationalUnitRole.objects.filter(
                manage_role=True
            ).first()
            r_user, _ = OrganisationalUnitMember.objects.get_or_create(
                unit=org_unit, member=self.request.user
            )
            if management_role:
                r_user.roles.add(management_role)
                org_unit.sync_permissions()
        return super_response


@permission_required_or_403(
    "jobtracker.manage_members", (OrganisationalUnit, "slug", "slug")
)
def organisationalunit_add(request, slug):
    org_unit = get_object_or_404(OrganisationalUnit, slug=slug)

    data = dict()
    if request.method == "POST":
        form = OrganisationalUnitMemberForm(request.POST, org_unit=org_unit)
        if form.is_valid():
            membership = form.save(commit=False)
            existing = OrganisationalUnitMember.objects.filter(
                member=membership.member, unit=org_unit
            ).first()
            if existing is not None and existing.left_date is None:
                form.add_error("member", "User is already a member")
                data["form_is_valid"] = False
            elif existing is not None:
                # They'd left: bring the old membership (and its roles) back.
                existing.reopen()
                messages.info(
                    request,
                    "Re-added " + str(existing.member) + " to " + org_unit.name,
                )
                data["form_is_valid"] = True
            else:
                membership.unit = org_unit
                membership.inviter = request.user
                membership.save()
                messages.info(
                    request,
                    "Added " + str(membership.member) + " to " + org_unit.name,
                )
                data["form_is_valid"] = True
        else:
            messages.error(request, "Error requesting membership. Please report this!")
            data["form_is_valid"] = False
    else:
        form = OrganisationalUnitMemberForm(org_unit=org_unit)

    context = {"orgUnit": org_unit, "form": form}
    data["html_form"] = loader.render_to_string(
        "jobtracker/modals/organisationalunit_add.html", context, request=request
    )
    return JsonResponse(data)


def _preload_unit_member(
    org_unit,
    requesting_user,
    email,
    first_name="",
    last_name="",
    site_group=None,
    unit_roles=None,
    can_assign_site_roles=False,
    can_reactivate=False,
):
    """Create (or adopt) a user by email and attach site + unit roles.

    A real ``User`` row is created up-front so that first login (SSO adopts by
    email) picks up the pre-assigned roles. Returns ``(user, user_created)``.
    A deactivated account is only reactivated when ``can_reactivate`` (the
    requester holds ``manage_user``); otherwise it is added but stays
    deactivated - callers check ``user.is_active`` to report that. A
    membership the person had left is reopened.
    Does NOT sync unit permissions — the caller should call
    ``org_unit.sync_permissions()`` once after processing (so a bulk import only
    syncs once).
    """
    email = (email or "").strip()
    user = User.objects.filter(email__iexact=email).first()
    if user is not None and user.pk == requesting_user.pk and not requesting_user.is_superuser:
        raise PermissionDenied("You can't pre-load yourself.")
    user_created = False
    if user is None:
        user = User(
            email=email,
            first_name=(first_name or "").strip(),
            last_name=(last_name or "").strip(),
            is_active=True,
        )
        user.set_unusable_password()
        user.save()
        user_created = True
    elif not user.is_active and can_reactivate:
        # Re-importing a deactivated account reactivates it, so a person
        # who was off-boarded and later returns regains access to the unit.
        # Site-wide effect, so only for manage_user holders (audited).
        user.set_active_status(True)

    # Site (global) role. Only an assigner with manage_user may pick an
    # elevated role; everyone else (and every new user) gets the default role.
    group_to_add = None
    if can_assign_site_roles and site_group:
        group_to_add = site_group
    elif user_created:
        group_to_add = PreloadUnitMemberForm.get_default_site_group()
    if group_to_add:
        user.groups.add(group_to_add)

    # Unit membership + roles
    membership, _ = OrganisationalUnitMember.objects.get_or_create(
        unit=org_unit, member=user
    )
    if not membership.inviter:
        membership.inviter = requesting_user
        membership.save()
    membership.reopen()
    if unit_roles:
        membership.roles.add(*unit_roles)

    return user, user_created


def _send_preload_notification(user):
    """Email a pre-loaded user to let them know they have access (SSO-friendly)."""
    from constance import config
    from notifications.email import send_templated_email

    if not config.EMAIL_ENABLED:
        return
    context = {
        "SITE_DOMAIN": settings.SITE_DOMAIN,
        "SITE_PROTO": settings.SITE_PROTO,
        "title": "You've been granted access to CHAOTICA",
        "action_link": ext_reverse(reverse("login")),
    }
    send_templated_email("emails/user_preloaded.html", context, [user.email])


@permission_required_or_403(
    "jobtracker.manage_members", (OrganisationalUnit, "slug", "slug")
)
def organisationalunit_preload_member(request, slug):
    org_unit = get_object_or_404(OrganisationalUnit, slug=slug)

    data = dict()
    data["form_is_valid"] = False
    if request.method == "POST":
        form = PreloadUnitMemberForm(
            request.POST, requesting_user=request.user, org_unit=org_unit
        )
        if form.is_valid():
            with transaction.atomic():
                user, created = _preload_unit_member(
                    org_unit=org_unit,
                    requesting_user=request.user,
                    email=form.cleaned_data["email"],
                    first_name=form.cleaned_data.get("first_name", ""),
                    last_name=form.cleaned_data.get("last_name", ""),
                    site_group=form.cleaned_data.get("site_role"),
                    unit_roles=form.cleaned_data.get("unit_roles"),
                    can_assign_site_roles=form.can_assign_site_roles,
                    can_reactivate=form.can_assign_site_roles,
                )
                org_unit.sync_permissions()
            if form.cleaned_data.get("send_email") and user.is_active:
                _send_preload_notification(user)
            if not user.is_active:
                messages.warning(
                    request,
                    "Added %s to %s, but the account is deactivated - ask an "
                    "admin to reactivate it." % (user.email, org_unit.name),
                )
            elif created:
                messages.success(
                    request, "Pre-loaded %s into %s" % (user.email, org_unit.name)
                )
            else:
                messages.success(
                    request, "Added %s to %s" % (user.email, org_unit.name)
                )
            data["form_is_valid"] = True
    else:
        form = PreloadUnitMemberForm(requesting_user=request.user, org_unit=org_unit)

    context = {"orgUnit": org_unit, "form": form}
    data["html_form"] = loader.render_to_string(
        "jobtracker/modals/organisationalunit_preload.html", context, request=request
    )
    return JsonResponse(data)


UNIT_MEMBER_CSV_HEADERS = [
    "email",
    "first_name",
    "last_name",
    "site_role",
    "unit_roles",
]


@permission_required_or_403(
    "jobtracker.manage_members", (OrganisationalUnit, "slug", "slug")
)
@require_http_methods(["GET", "POST"])
def organisationalunit_import_members(request, slug):
    from chaotica_utils.utils import email_domain_allowed

    org_unit = get_object_or_404(OrganisationalUnit, slug=slug)
    can_assign_site_roles = request.user.has_perm("chaotica_utils.manage_user")

    if request.method == "POST":
        form = ImportUnitMembersForm(request.POST, request.FILES)
        if form.is_valid():
            csv_file = form.cleaned_data["csv_file"]
            send_email = form.cleaned_data.get("send_email")

            imported_count = 0
            created_count = 0
            failed_rows = []
            created_users = []

            try:
                text_file = io.TextIOWrapper(csv_file.file, encoding="utf-8-sig")
                reader = csv.DictReader(text_file)

                # Force the whole file to be read now so encoding/parse problems
                # surface as a clear message rather than blowing up mid-loop.
                try:
                    fieldnames = reader.fieldnames
                    rows = list(reader)
                except UnicodeDecodeError:
                    messages.error(
                        request,
                        "The file could not be read as text. Re-save it as "
                        "'CSV UTF-8' (not another encoding) and try again.",
                    )
                    return redirect(
                        "organisationalunit_import_members", slug=org_unit.slug
                    )
                except csv.Error as e:
                    messages.error(request, f"The file isn't a valid CSV: {e}")
                    return redirect(
                        "organisationalunit_import_members", slug=org_unit.slug
                    )

                normalised_headers = [
                    (f or "").strip().lower() for f in (fieldnames or [])
                ]
                if not any(normalised_headers):
                    messages.error(
                        request, "The file appears to be empty - it has no header row."
                    )
                    return redirect(
                        "organisationalunit_import_members", slug=org_unit.slug
                    )
                if "email" not in normalised_headers:
                    messages.error(
                        request,
                        "CSV file must include an 'email' column. Columns found: "
                        + ", ".join(h for h in normalised_headers if h),
                    )
                    return redirect(
                        "organisationalunit_import_members", slug=org_unit.slug
                    )
                if not rows:
                    messages.error(
                        request,
                        "The file has a header row but no data rows to import.",
                    )
                    return redirect(
                        "organisationalunit_import_members", slug=org_unit.slug
                    )

                # Lookup maps built once
                role_by_name = {
                    r.name.strip().lower(): r
                    for r in OrganisationalUnitRole.objects.all()
                }
                assignable_role_pks = set(
                    org_unit.assignable_roles(request.user).values_list("pk", flat=True)
                )
                deactivated_emails = []
                default_unit_role = OrganisationalUnitRole.objects.filter(
                    default_role=True
                ).first()
                group_by_name = {
                    g.name.lower(): g
                    for g in Group.objects.filter(
                        name__startswith=settings.GLOBAL_GROUP_PREFIX
                    )
                }

                # One sync_permissions() at the end, not one per row's roles.
                from ..models.orgunit import deferred_role_sync

                with transaction.atomic(), deferred_role_sync():
                    for row_num, raw in enumerate(rows, start=2):
                        row = {
                            (k or "").strip().lower(): (v or "").strip()
                            for k, v in raw.items()
                        }
                        email = row.get("email", "")
                        if not email:
                            failed_rows.append(
                                {"row": row_num, "email": "", "reason": "Missing email"}
                            )
                            continue

                        if not email_domain_allowed(email):
                            failed_rows.append(
                                {
                                    "row": row_num,
                                    "email": email,
                                    "reason": "Email domain is not on the allowlist",
                                }
                            )
                            continue

                        if (
                            email.lower() == (request.user.email or "").lower()
                            and not request.user.is_superuser
                        ):
                            failed_rows.append(
                                {
                                    "row": row_num,
                                    "email": email,
                                    "reason": "You can't pre-load yourself",
                                }
                            )
                            continue

                        # Unit roles (semicolon/comma separated names)
                        unit_roles = []
                        bad_role = None
                        for rn in re.split(r"[;,]", row.get("unit_roles", "")):
                            rn = rn.strip().lower()
                            if not rn:
                                continue
                            role = role_by_name.get(rn)
                            if role is None:
                                bad_role = rn
                                break
                            unit_roles.append(role)
                        if bad_role:
                            failed_rows.append(
                                {
                                    "row": row_num,
                                    "email": email,
                                    "reason": f"Unknown unit role '{bad_role}'",
                                }
                            )
                            continue
                        if not unit_roles and default_unit_role:
                            unit_roles = [default_unit_role]
                        over_ceiling = [
                            r.name for r in unit_roles if r.pk not in assignable_role_pks
                        ]
                        if over_ceiling:
                            failed_rows.append(
                                {
                                    "row": row_num,
                                    "email": email,
                                    "reason": "You can't assign unit role(s) "
                                    + ", ".join(f"'{n}'" for n in over_ceiling),
                                }
                            )
                            continue

                        # Site role (only honoured for privileged importers)
                        site_group = None
                        if can_assign_site_roles and row.get("site_role"):
                            label = row["site_role"].strip()
                            site_group = group_by_name.get(
                                label.lower()
                            ) or group_by_name.get(
                                (settings.GLOBAL_GROUP_PREFIX + label).lower()
                            )
                            if site_group is None:
                                failed_rows.append(
                                    {
                                        "row": row_num,
                                        "email": email,
                                        "reason": f"Unknown site role '{label}'",
                                    }
                                )
                                continue

                        try:
                            user, created = _preload_unit_member(
                                org_unit=org_unit,
                                requesting_user=request.user,
                                email=email,
                                first_name=row.get("first_name", ""),
                                last_name=row.get("last_name", ""),
                                site_group=site_group,
                                unit_roles=unit_roles,
                                can_assign_site_roles=can_assign_site_roles,
                                can_reactivate=can_assign_site_roles,
                            )
                            imported_count += 1
                            if not user.is_active:
                                deactivated_emails.append(user.email)
                            if created:
                                created_count += 1
                                if send_email:
                                    created_users.append(user)
                        except Exception as e:
                            failed_rows.append(
                                {
                                    "row": row_num,
                                    "email": email,
                                    "reason": f"Unexpected error - {e}",
                                }
                            )

                    org_unit.sync_permissions()

                # Send emails after the transaction commits
                if send_email:
                    for user in created_users:
                        _send_preload_notification(user)

                if imported_count:
                    summary = f"Imported {imported_count} member(s) into {org_unit.name}"
                    if created_count:
                        summary += f" ({created_count} newly created)"
                    messages.success(request, summary)
                if deactivated_emails:
                    messages.warning(
                        request,
                        "These accounts are deactivated and stay deactivated - "
                        "ask an admin to reactivate them: "
                        + ", ".join(deactivated_emails),
                    )

                # Clean import - nothing to review, head back to the unit.
                if not failed_rows:
                    return redirect("organisationalunit_detail", slug=org_unit.slug)

                # Some rows failed - stay on this page and show exactly what and why.
                messages.error(
                    request,
                    f"{len(failed_rows)} row(s) could not be imported - "
                    "see the details below.",
                )
                context = {
                    "orgUnit": org_unit,
                    "form": ImportUnitMembersForm(),
                    "imported_count": imported_count,
                    "created_count": created_count,
                    "failed_rows": failed_rows,
                    "total_rows": len(rows),
                }
                context = {**context, **page_defaults(request)}
                template = loader.get_template("jobtracker/import_members.html")
                return HttpResponse(template.render(context, request))

            except Exception as e:
                messages.error(request, f"Error processing CSV file: {e}")
                return redirect("organisationalunit_import_members", slug=org_unit.slug)
    else:
        form = ImportUnitMembersForm()

    context = {"orgUnit": org_unit, "form": form}
    context = {**context, **page_defaults(request)}
    template = loader.get_template("jobtracker/import_members.html")
    return HttpResponse(template.render(context, request))


@permission_required_or_403(
    "jobtracker.manage_members", (OrganisationalUnit, "slug", "slug")
)
@require_http_methods(["GET"])
def download_unit_members_template(request, slug):
    org_unit = get_object_or_404(OrganisationalUnit, slug=slug)
    response = HttpResponse(content_type="text/csv")
    response["Content-Disposition"] = 'attachment; filename="unit_members_template.csv"'
    writer = csv.writer(response)
    writer.writerow(UNIT_MEMBER_CSV_HEADERS)
    writer.writerow(
        ["user@example.com", "Ada", "Lovelace", "User", "Consultant;Scoper"]
    )
    writer.writerow(["another@example.com", "Alan", "Turing", "", "Consultant"])
    return response


@unit_permission_required_or_403(
    "jobtracker.manage_members", (OrganisationalUnit, "slug", "slug")
)
def organisationalunit_manage_roles(request, slug, member_pk):
    org_unit = get_object_or_404(OrganisationalUnit, slug=slug)
    membership = get_object_or_404(
        OrganisationalUnitMember, unit=org_unit, pk=member_pk
    )

    # Silly thing... lets not be able to modify our own account unless we're an admin
    if (
        OrganisationalUnitMember.objects.filter(
            member=request.user, pk=member_pk
        ).exists()
        and not request.user.is_superuser
    ):
        # Naughty naughty...
        return HttpResponseBadRequest()

    # Okay, lets go!
    data = dict()
    if request.method == "POST":
        # Roles above the requester's ceiling aren't offered, so keep any the
        # member already holds rather than silently stripping them.
        kept_roles = list(
            membership.roles.exclude(pk__in=org_unit.assignable_roles(request.user))
        )
        form = OrganisationalUnitMemberRolesForm(
            request.POST, instance=membership, org_unit=org_unit,
            requesting_user=request.user,
        )
        if form.is_valid():
            membership = form.save()
            if kept_roles:
                membership.roles.add(*kept_roles)
            # Lets update the unit's permissions...
            membership.unit.sync_permissions()
            data["form_is_valid"] = True
        else:
            messages.error(request, "Error requesting membership. Please report this!")
            data["form_is_valid"] = False
    else:
        form = OrganisationalUnitMemberRolesForm(
            instance=membership, org_unit=org_unit, requesting_user=request.user
        )

    context = {"orgUnit": org_unit, "membership": membership, "form": form}
    data["html_form"] = loader.render_to_string(
        "jobtracker/modals/organisationalunit_manage_roles.html",
        context,
        request=request,
    )
    return JsonResponse(data)


@unit_permission_required_or_403(
    "jobtracker.manage_members", (OrganisationalUnit, "slug", "slug")
)
def organisationalunit_remove_member(request, slug, member_pk):
    """Offboard a member from the unit (soft-leave via ``left_date``).

    Keeps the membership row (and its history) but sets ``left_date`` so the
    member drops out of every active-membership view and their unit
    permissions are revoked. If the member was also a lead, that is cleared
    too so they don't retain manager rights via ``ensure_lead_memberships``.
    """
    org_unit = get_object_or_404(OrganisationalUnit, slug=slug)
    membership = get_object_or_404(
        OrganisationalUnitMember, unit=org_unit, pk=member_pk, left_date__isnull=True
    )

    # Don't let a manager remove their own membership (unless superuser) - the
    # same guard used by manage_roles, so you can't accidentally lock yourself out.
    if membership.member == request.user and not request.user.is_superuser:
        return HttpResponseBadRequest()

    data = dict()
    if request.method == "POST":
        member = membership.member
        org_unit.leads.remove(member)
        membership.left_date = timezone.now()
        membership.save()
        # Clear the leaver's unit permissions (expected perms for a left member
        # are empty, so this revokes everything they held).
        org_unit.sync_permissions(users=[member])
        messages.info(request, "Removed " + str(member) + " from " + org_unit.name)
        data["form_is_valid"] = True

    context = {"orgUnit": org_unit, "membership": membership}
    data["html_form"] = loader.render_to_string(
        "jobtracker/modals/organisationalunit_remove_member.html",
        context,
        request=request,
    )
    return JsonResponse(data)


@unit_permission_required_or_403(
    "jobtracker.manage_members", (OrganisationalUnit, "slug", "slug")
)
def organisationalunit_rejoin_member(request, slug, member_pk):
    """Bring a former member back into the unit with the roles they had."""
    org_unit = get_object_or_404(OrganisationalUnit, slug=slug)
    membership = get_object_or_404(
        OrganisationalUnitMember, unit=org_unit, pk=member_pk, left_date__isnull=False
    )

    data = dict()
    if request.method == "POST":
        membership.reopen()
        messages.info(
            request, "Re-added " + str(membership.member) + " to " + org_unit.name
        )
        data["form_is_valid"] = True

    context = {"orgUnit": org_unit, "membership": membership}
    data["html_form"] = loader.render_to_string(
        "jobtracker/modals/organisationalunit_rejoin_member.html",
        context,
        request=request,
    )
    return JsonResponse(data)


@unit_permission_required_or_403(
    "jobtracker.manage_members", (OrganisationalUnit, "slug", "slug")
)
def organisationalunit_toggle_lead(request, slug, member_pk):
    """Promote a member to unit lead, or demote them again.

    Leads confer manager rights via ``ensure_lead_memberships``; adding a lead
    calls it so they gain the management role. Demoting a lead drops the
    ``leads`` m2m and strips the management role it granted (mirroring the
    promotion), then re-syncs permissions.
    """
    org_unit = get_object_or_404(OrganisationalUnit, slug=slug)
    membership = get_object_or_404(
        OrganisationalUnitMember, unit=org_unit, pk=member_pk, left_date__isnull=True
    )
    is_lead = org_unit.leads.filter(pk=membership.member_id).exists()

    data = dict()
    if request.method == "POST":
        member = membership.member
        if is_lead:
            org_unit.leads.remove(member)
            # Drop the management role the lead status granted, so demoting a
            # lead actually removes their manager rights.
            management_role = OrganisationalUnitRole.objects.filter(
                manage_role=True
            ).first()
            if management_role:
                membership.roles.remove(management_role)
            org_unit.sync_permissions(users=[member])
            messages.info(
                request, str(member) + " is no longer a lead of " + org_unit.name
            )
        else:
            org_unit.leads.add(member)
            # Grants the management role + syncs permissions.
            org_unit.ensure_lead_memberships()
            messages.info(
                request, str(member) + " is now a lead of " + org_unit.name
            )
        data["form_is_valid"] = True

    context = {"orgUnit": org_unit, "membership": membership, "is_lead": is_lead}
    data["html_form"] = loader.render_to_string(
        "jobtracker/modals/organisationalunit_toggle_lead.html",
        context,
        request=request,
    )
    return JsonResponse(data)


# ---------------------------------------------------------------------------
# Finance tab: support-team template, loaded cost rates and settings.
# All gated on the dedicated ``can_view_loaded_costs`` unit permission so the
# whole surface lives in the main UI (no Django admin needed).
# ---------------------------------------------------------------------------


@permission_required_or_403(
    "jobtracker.can_view_loaded_costs", (OrganisationalUnit, "slug", "slug")
)
def organisationalunit_finance_settings(request, slug):
    """Edit the unit's finance settings (support premium default)."""
    org_unit = get_object_or_404(OrganisationalUnit, slug=slug)
    data = dict()
    if request.method == "POST":
        form = OrganisationalUnitFinanceSettingsForm(request.POST, instance=org_unit)
        if form.is_valid():
            form.save()
            data["form_is_valid"] = True
        else:
            data["form_is_valid"] = False
            data["form_errors"] = form.errors
    else:
        form = OrganisationalUnitFinanceSettingsForm(instance=org_unit)

    context = {"orgUnit": org_unit, "form": form}
    data["html_form"] = loader.render_to_string(
        "jobtracker/modals/organisationalunit_finance_settings.html",
        context,
        request=request,
    )
    return JsonResponse(data)


@permission_required_or_403(
    "jobtracker.can_view_loaded_costs", (OrganisationalUnit, "slug", "slug")
)
def organisationalunit_support_template_add(request, slug, profile_pk):
    org_unit = get_object_or_404(OrganisationalUnit, slug=slug)
    profile = get_object_or_404(SupportProfile, pk=profile_pk, unit=org_unit)
    data = dict()
    if request.method == "POST":
        form = SupportTemplateMemberForm(request.POST, profile=profile)
        if form.is_valid():
            member = form.save(commit=False)
            member.profile = profile
            member.save()
            data["form_is_valid"] = True
        else:
            data["form_is_valid"] = False
            data["form_errors"] = form.errors
    else:
        form = SupportTemplateMemberForm(profile=profile)

    context = {"orgUnit": org_unit, "form": form}
    data["html_form"] = loader.render_to_string(
        "jobtracker/modals/organisationalunit_support_template_form.html",
        context,
        request=request,
    )
    return JsonResponse(data)


@permission_required_or_403(
    "jobtracker.can_view_loaded_costs", (OrganisationalUnit, "slug", "slug")
)
def organisationalunit_support_template_edit(request, slug, pk):
    org_unit = get_object_or_404(OrganisationalUnit, slug=slug)
    member = get_object_or_404(
        OrganisationalUnitSupportTemplateMember, pk=pk, unit=org_unit
    )
    data = dict()
    if request.method == "POST":
        form = SupportTemplateMemberForm(request.POST, instance=member)
        if form.is_valid():
            form.save()
            data["form_is_valid"] = True
        else:
            data["form_is_valid"] = False
            data["form_errors"] = form.errors
    else:
        form = SupportTemplateMemberForm(instance=member)

    context = {"orgUnit": org_unit, "form": form}
    data["html_form"] = loader.render_to_string(
        "jobtracker/modals/organisationalunit_support_template_form.html",
        context,
        request=request,
    )
    return JsonResponse(data)


@permission_required_or_403(
    "jobtracker.can_view_loaded_costs", (OrganisationalUnit, "slug", "slug")
)
def organisationalunit_support_template_delete(request, slug, pk):
    org_unit = get_object_or_404(OrganisationalUnit, slug=slug)
    member = get_object_or_404(
        OrganisationalUnitSupportTemplateMember, pk=pk, unit=org_unit
    )
    data = dict()
    if request.method == "POST":
        if request.POST.get("user_action") == "approve_action":
            member.delete()
            data["form_is_valid"] = True
        else:
            data["form_is_valid"] = False

    context = {"orgUnit": org_unit, "instance": member}
    data["html_form"] = loader.render_to_string(
        "jobtracker/modals/organisationalunit_support_template_delete.html",
        context,
        request=request,
    )
    return JsonResponse(data)


@permission_required_or_403(
    "jobtracker.can_view_loaded_costs", (OrganisationalUnit, "slug", "slug")
)
def organisationalunit_support_profile_add(request, slug):
    return _support_profile_form(request, slug)


@permission_required_or_403(
    "jobtracker.can_view_loaded_costs", (OrganisationalUnit, "slug", "slug")
)
def organisationalunit_support_profile_edit(request, slug, pk):
    return _support_profile_form(request, slug, pk)


def _support_profile_form(request, slug, pk=None):
    org_unit = get_object_or_404(OrganisationalUnit, slug=slug)
    profile = (
        get_object_or_404(SupportProfile, pk=pk, unit=org_unit) if pk else None
    )
    data = dict()
    if request.method == "POST":
        form = SupportProfileForm(request.POST, instance=profile, unit=org_unit)
        if form.is_valid():
            obj = form.save(commit=False)
            obj.unit = org_unit
            obj.save()
            data["form_is_valid"] = True
        else:
            data["form_is_valid"] = False
            data["form_errors"] = form.errors
    else:
        form = SupportProfileForm(instance=profile, unit=org_unit)

    context = {"orgUnit": org_unit, "form": form, "instance": profile}
    data["html_form"] = loader.render_to_string(
        "jobtracker/modals/organisationalunit_support_profile_form.html",
        context,
        request=request,
    )
    return JsonResponse(data)


@permission_required_or_403(
    "jobtracker.can_view_loaded_costs", (OrganisationalUnit, "slug", "slug")
)
def organisationalunit_support_profile_delete(request, slug, pk):
    """Delete a profile. Jobs using it keep their support rows (and cash-outs)
    but fall back to the unit premium; the default passes to another profile."""
    org_unit = get_object_or_404(OrganisationalUnit, slug=slug)
    profile = get_object_or_404(SupportProfile, pk=pk, unit=org_unit)
    context = {
        "orgUnit": org_unit,
        "instance": profile,
        "job_count": profile.jobs.count(),
    }
    data = dict()
    if request.method == "POST":
        if request.POST.get("user_action") == "approve_action":
            profile.delete()
            data["form_is_valid"] = True
        else:
            data["form_is_valid"] = False

    data["html_form"] = loader.render_to_string(
        "jobtracker/modals/organisationalunit_support_profile_delete.html",
        context,
        request=request,
    )
    return JsonResponse(data)


@login_required
@unit_permission_required_or_403(
    "jobtracker.can_view_all_leave_requests", (OrganisationalUnit, "slug", "slug")
)
def orgunit_billing_partial(request, slug):
    """Billing tab: active members' coded / uncoded hours for a period.

    It shows everyone's leave/sick and support hours, so it needs
    ``can_view_all_leave_requests`` (Service Delivery and Manager), not just
    job visibility."""
    from .helpers import _render_cohort_billing

    unit = get_object_or_404(OrganisationalUnit, slug=slug)
    return _render_cohort_billing(
        request,
        User.objects.filter(
            pk__in=unit.get_activeMemberships().values("member_id")
        ),
        reverse("orgunit_billing_partial", kwargs={"slug": unit.slug}),
    )
