from decimal import Decimal
from ..selectors.jobs import (
    can_view_loaded_costs,
    job_sales_summary,
    job_support_roles,
    phases_missing_billing_code,
)
from django.shortcuts import get_object_or_404, render
from django.contrib import messages
from django.urls import reverse
from django.http import (
    HttpResponseRedirect,
    HttpResponseBadRequest,
    HttpResponseForbidden,
    JsonResponse,
)
from django.template import loader
from django.core.exceptions import ValidationError
from django.db.models import Q
from django.contrib.auth.mixins import UserPassesTestMixin
from guardian.shortcuts import get_objects_for_user
from ..decorators import unit_permission_required_or_403, job_permission_required_or_403
from ..mixins import UnitPermissionRequiredMixin, JobPermissionRequiredMixin, PrefetchRelatedMixin
from django.views import View
from django.views.decorators.http import require_http_methods
from django.views.generic.list import ListView
from django.views.generic.detail import DetailView
from django.views.generic.edit import CreateView
from django.urls import reverse_lazy
from django_select2.views import AutoResponseView
from chaotica_utils.views import log_system_activity, ChaoticaBaseView
from chaotica_utils.mixins import ObjectActivityMixin
from chaotica_utils.enums import UnitRoles
from ..models import (
    Job,
    JobSupportTeamRole,
    BillingCode,
    TimeSlot,
    TimeSlotType,
    OrganisationalUnit,
    WorkflowTask,
    Contact,
    Link,
)
from ..forms import (
    ScopeInlineForm,
    DeliveryTimeSlotModalForm,
    AddNote,
    JobForm,
    JobDetailsSectionForm,
    JobContactsSectionForm,
    AssignUserField,
    AssignJobFramework,
    job_billingcode_formset,
    JobSupportTeamRoleForm,
    LinkForm,
)
from django.db import transaction
from ..enums import JobStatuses, PhaseStatuses, TimeSlotDeliveryRole, DefaultTimeSlotTypes, LinkType
from ..models import ScheduleActionType
from .. import schedule_history
from .helpers import _process_assign_user, _process_assign_contact
from chaotica_utils.utils import ext_reverse
from chaotica_utils.utils.support_budget import fmt_decimal, support_draw_message
import logging


logger = logging.getLogger(__name__)

# TODO: setup events for schedule so it comes back with member's only

# TODO: Permissions for jobs needs revisiting. TLDR; deal with non unit members
# by adding them permissions directly to the job


@job_permission_required_or_403(
    "jobtracker.can_manage_framework_job", (Job, "slug", "slug")
)
def assign_job_framework(request, slug):
    job = get_object_or_404(Job, slug=slug)
    data = dict()
    if request.method == "POST":
        form = AssignJobFramework(request.POST, instance=job)
        if form.is_valid():
            job = form.save()
            framework = job.associated_framework
            if (
                framework
                and "associated_framework" in form.changed_data
                and framework.apply_billing_code(job, request.user)
            ):
                messages.info(
                    request,
                    "Added the framework's billing code {} to this job.".format(
                        framework.billing_code.code
                    ),
                )
            data["form_is_valid"] = True
        else:
            data["form_is_valid"] = False
    else:
        form = AssignJobFramework(instance=job)

    context = {
        "form": form,
        "job": job,
    }
    data["html_form"] = loader.render_to_string(
        "modals/assign_job_framework.html", context, request=request
    )
    return JsonResponse(data)


@job_permission_required_or_403("jobtracker.can_update_job", (Job, "slug", "slug"))
def assign_job_billingcodes(request, slug):
    job = get_object_or_404(Job, slug=slug)
    return _process_assign_billingcodes(
        request,
        target=job,
        formset_cls=job_billingcode_formset(),
        client=job.client,
        template="modals/assign_job_billingcodes.html",
        extra_context={"job": job},
    )


def _process_assign_billingcodes(
    request, target, formset_cls, client, template, extra_context
):
    """Shared handler for the job/phase/project billing-code assign modals.

    Renders/saves an inline formset of :class:`BillingCodeAssignment` rows,
    stamping ``created_by`` on new rows. Returns the ``js-submit-modal-form``
    JSON envelope the modal JS expects.
    """
    from ..forms import InlineBillingCodeForm

    # Point the code select2 at the shared autocomplete, narrowed to the
    # target's client for relevance (security still comes from ``for_user``).
    autocomplete_url = reverse("billingcode-autocomplete")
    if client is not None:
        autocomplete_url += f"?client={client.pk}"

    data = dict()
    if request.method == "POST":
        formset = formset_cls(
            request.POST,
            instance=target,
            client=client,
            autocomplete_url=autocomplete_url,
        )
        if formset.is_valid():
            instances = formset.save(commit=False)
            for obj in instances:
                if obj.created_by_id is None:
                    obj.created_by = request.user
                obj.save()
            for obj in formset.deleted_objects:
                obj.delete()
            data["form_is_valid"] = True
        else:
            data["form_is_valid"] = False
    else:
        formset = formset_cls(
            instance=target, client=client, autocomplete_url=autocomplete_url
        )

    can_add_billingcode = request.user.has_perm("jobtracker.add_billingcode")
    newcode_form = None
    if can_add_billingcode:
        newcode_form = InlineBillingCodeForm(
            prefix="newbc",
            user=request.user,
            initial={"client": client.pk if client is not None else None},
        )

    context = {
        "formset": formset,
        "target": target,
        "newcode_form": newcode_form,
        "can_add_billingcode": can_add_billingcode,
    }
    context.update(extra_context or {})
    data["html_form"] = loader.render_to_string(template, context, request=request)
    return JsonResponse(data)


@job_permission_required_or_403("jobtracker.can_assign_poc_job", (Job, "slug", "slug"))
def assign_job_poc(request, slug):
    job = get_object_or_404(Job, slug=slug)
    contacts = Contact.objects.filter(company=job.client)
    return _process_assign_contact(
        request, job, "primary_client_poc", contacts=contacts
    )


@job_permission_required_or_403("jobtracker.can_update_job", (Job, "slug", "slug"))
def assign_job_field(request, slug, field):
    valid_fields = [
        "account_manager",
        "dep_account_manager",
        "scoped_by",
        "scoped_signed_off_by",
    ]
    job = get_object_or_404(Job, slug=slug)
    if field in valid_fields:
        if field == "scoped_by":
            return _process_assign_user(request, job, field, multiple=True)
        else:
            return _process_assign_user(request, job, field)
    else:
        return HttpResponseBadRequest()


@job_permission_required_or_403("jobtracker.can_update_job", (Job, "slug", "slug"))
def assign_job_scoped(request, slug):
    job = get_object_or_404(Job, slug=slug)
    return _process_assign_user(request, job, "scoped_by", multiple=True)


#: section key -> (label, form class, needs ``user`` kwarg, required perm)
JOB_EDIT_SECTIONS = [
    ("details", "Details", JobDetailsSectionForm, True, "jobtracker.can_update_job"),
    ("contacts", "Client & Contacts", JobContactsSectionForm, True,
     "jobtracker.can_update_job"),
    ("scope", "Scope & Risk", ScopeInlineForm, False, "jobtracker.can_scope_jobs"),
]


@job_permission_required_or_403("jobtracker.can_update_job", (Job, "slug", "slug"))
def job_edit(request, slug):
    """Focused, single-page job editor with a left section nav.

    One surface for job editing (Details, Client & Contacts, Scope & Risk). Each
    section is its own form saved independently via a hidden ``section`` field.
    Replaces the old full-page JobUpdateView/JobUpdateScopeView and the per-card
    edit modals.
    """
    job = get_object_or_404(Job, slug=slug)
    posted = request.POST.get("section") if request.method == "POST" else None
    active = request.GET.get("section") or posted or JOB_EDIT_SECTIONS[0][0]

    sections = []
    for key, label, form_cls, needs_user, perm in JOB_EDIT_SECTIONS:
        editable = request.user.has_perm(perm, job)
        kwargs = {"instance": job}
        if needs_user:
            kwargs["user"] = request.user

        if request.method == "POST" and key == posted:
            if not editable:
                return HttpResponseBadRequest("You can't edit this section.")
            form = form_cls(request.POST, **kwargs)
            if form.is_valid():
                form.save()
                if form.changed_data:
                    log_system_activity(
                        job, "{} edited ({})".format(label, ", ".join(form.changed_data))
                    )
                messages.success(request, "{} saved.".format(label))
                return HttpResponseRedirect(
                    reverse("job_edit", kwargs={"slug": slug}) + "?section={}".format(key)
                )
            active = key
        else:
            form = form_cls(**kwargs)
        sections.append(
            {"key": key, "label": label, "form": form, "editable": editable}
        )

    if active not in {s["key"] for s in sections}:
        active = sections[0]["key"]

    from django import forms as djforms

    media = djforms.Media()
    for s in sections:
        media = media + s["form"].media

    return render(
        request,
        "jobtracker/job_edit.html",
        {
            "job": job,
            "sections": sections,
            "active_section": active,
            "form_media": media,
        },
    )


@job_permission_required_or_403("jobtracker.can_schedule_job", (Job, "slug", "slug"))
def change_job_schedule_slot(request, slug, pk=None):
    job = get_object_or_404(Job, slug=slug)
    slot = None
    if pk:
        slot = get_object_or_404(TimeSlot, pk=pk, phase__job=job)
    data = dict()
    if request.method == "POST":
        is_new = slot is None
        before = None if is_new else schedule_history.snapshot(slot)
        form = DeliveryTimeSlotModalForm(request.POST, instance=slot, slug=slug)
        if form.is_valid():
            slot = form.save(commit=False)
            slot.slot_type = TimeSlotType.get_builtin_object(
                DefaultTimeSlotTypes.DELIVERY
            )
            from .scheduler import _booking_rule_error

            error = _booking_rule_error(slot)
            try:
                if error:
                    raise ValidationError(error)
                slot.save()
            except ValidationError as e:
                # Booking rule / guard (phase finished / job not active).
                form.add_error(None, " ".join(e.messages))
                data["form_is_valid"] = False
                data["form_errors"] = form.errors
                data["html_form"] = loader.render_to_string(
                    "jobtracker/modals/job_slot.html", {"form": form, "job": job}, request=request
                )
                return JsonResponse(data)
            if is_new:
                schedule_history.record_creates(request.user, [slot])
            else:
                schedule_history.record(
                    request.user, ScheduleActionType.UPDATE,
                    [before], [schedule_history.snapshot(slot)],
                )
            data["form_is_valid"] = True
        else:
            data["form_is_valid"] = False
            data["form_errors"] = form.errors
    else:
        # Send the modal
        form = DeliveryTimeSlotModalForm(instance=slot, slug=slug)

    context = {"form": form, "job": job}
    data["html_form"] = loader.render_to_string(
        "jobtracker/modals/job_slot.html", context, request=request
    )
    return JsonResponse(data)


@job_permission_required_or_403("jobtracker.manage_members", (Job, "slug", "slug"))
def job_support_team_add(request, slug):
    job = get_object_or_404(Job, slug=slug)
    data = dict()
    if request.method == "POST":
        form = JobSupportTeamRoleForm(request.POST, job=job)
        if form.is_valid():
            role = form.save(commit=False)
            role.job = job
            role.save()
            log_system_activity(
                job,
                "{user} added at {pct}% as {role} support role.".format(
                    user=role.user,
                    pct=fmt_decimal(role.profile_percent),
                    role=role.get_role_display(),
                ),
                author=request.user,
            )
            data["form_is_valid"] = True
        else:
            data["form_is_valid"] = False
            data["form_errors"] = form.errors
    else:
        # Send the modal
        form = JobSupportTeamRoleForm(job=job)

    context = {"form": form, "job": job}
    data["html_form"] = loader.render_to_string(
        "jobtracker/modals/job_support_team_form.html", context, request=request
    )
    return JsonResponse(data)


@job_permission_required_or_403("jobtracker.manage_members", (Job, "slug", "slug"))
def job_support_team_edit(request, slug, pk):
    job = get_object_or_404(Job, slug=slug)
    support_role = get_object_or_404(JobSupportTeamRole, pk=pk, job=job)
    data = dict()
    if request.method == "POST":
        form = JobSupportTeamRoleForm(request.POST, instance=support_role, job=job)
        if form.is_valid():
            role = form.save(commit=False)
            # Manual edit: protect this row from being reset by a template re-apply.
            role.is_overridden = True
            role.save()
            # Only a real change is worth an audit entry (re-saving the modal
            # unchanged still marks the row overridden).
            if form.has_changed():
                log_system_activity(
                    job,
                    "{user} updated to {pct}% as {role} support role.".format(
                        user=role.user,
                        pct=fmt_decimal(role.profile_percent),
                        role=role.get_role_display(),
                    ),
                    author=request.user,
                )
            data["form_is_valid"] = True
        else:
            data["form_is_valid"] = False
            data["form_errors"] = form.errors
    else:
        # Send the modal
        form = JobSupportTeamRoleForm(instance=support_role, job=job)

    context = {"form": form, "job": job}
    data["html_form"] = loader.render_to_string(
        "jobtracker/modals/job_support_team_form.html", context, request=request
    )
    return JsonResponse(data)


@job_permission_required_or_403("jobtracker.manage_members", (Job, "slug", "slug"))
def job_support_team_mark_used(request, slug, pk):
    job = get_object_or_404(Job, slug=slug)
    support_role = get_object_or_404(JobSupportTeamRole, pk=pk, job=job)
    data = dict()
    if request.method == "POST":
        if request.POST.get("user_action") == "approve_action":
            support_role.billed_hours = support_role.allocated_hours
            support_role.save()
            log_system_activity(
                job,
                "{user} support allocation marked as used.".format(
                    user=support_role.user
                ),
                author=request.user,
            )
            data["form_is_valid"] = True
        else:
            data["form_is_valid"] = False

    context = {"job": job, "instance": support_role}
    data["html_form"] = loader.render_to_string(
        "jobtracker/modals/job_support_team_mark_used.html", context, request=request
    )
    return JsonResponse(data)


@job_permission_required_or_403("jobtracker.manage_members", (Job, "slug", "slug"))
def job_support_team_delete(request, slug, pk):
    job = get_object_or_404(Job, slug=slug)
    support_role = get_object_or_404(JobSupportTeamRole, pk=pk, job=job)
    has_draws = support_role.draws.exists()
    data = dict()
    if request.method == "POST":
        if has_draws:
            # Cash-outs are financial records (FK is PROTECT): reverse them first.
            data["form_is_valid"] = False
        elif request.POST.get("user_action") == "approve_action":
            support_role.delete()
            log_system_activity(
                job,
                "{user} deleted from support role.".format(user=support_role.user),
                author=request.user,
            )
            data["form_is_valid"] = True
        else:
            data["form_is_valid"] = False

    context = {"job": job, "instance": support_role, "has_draws": has_draws}
    data["html_form"] = loader.render_to_string(
        "jobtracker/modals/job_support_team_delete.html", context, request=request
    )
    return JsonResponse(data)


@job_permission_required_or_403("jobtracker.manage_members", (Job, "slug", "slug"))
def job_support_team_apply_template(request, slug):
    """Choose / switch / re-apply the job's support profile.

    Applies the chosen unit profile's members (manually-edited rows are kept
    unless ``overwrite``; with ``replace`` people outside the profile are
    removed unless they have cash-outs). Finance users
    (``can_view_loaded_costs``) can also set the job's premium override.
    """
    from ..forms import JobSupportProfileForm

    job = get_object_or_404(Job, slug=slug)
    can_set_premium = request.user.is_superuser or request.user.has_perm(
        "jobtracker.can_view_loaded_costs", job.unit
    )
    data = dict()
    if request.method == "POST":
        form = JobSupportProfileForm(
            request.POST, job=job, can_set_premium=can_set_premium
        )
        if form.is_valid():
            profile = form.cleaned_data["profile"]
            summary = profile.apply_to_job(
                job,
                overwrite=form.cleaned_data["overwrite"],
                replace=form.cleaned_data["replace"],
            )
            msg = (
                "Support profile {profile} applied ({created} added, {updated} "
                "updated, {skipped} preserved, {removed} removed, {retained} kept "
                "with cash-outs).".format(profile=profile.name, **summary)
            )
            if can_set_premium:
                premium = form.cleaned_data.get("support_premium_override")
                if premium != job.support_premium_override:
                    Job.objects.filter(pk=job.pk).update(
                        support_premium_override=premium
                    )
                    msg += " Premium override {}.".format(
                        "set to {}%".format(premium) if premium is not None else "cleared"
                    )
            log_system_activity(job, msg, author=request.user)
            data["form_is_valid"] = True
        else:
            data["form_is_valid"] = False
            data["form_errors"] = form.errors
    else:
        form = JobSupportProfileForm(job=job, can_set_premium=can_set_premium)

    context = {
        "job": job,
        "form": form,
        "has_profiles": job.unit.support_profiles.exists(),
    }
    data["html_form"] = loader.render_to_string(
        "jobtracker/modals/job_support_team_apply_template.html",
        context,
        request=request,
    )
    return JsonResponse(data)


@job_permission_required_or_403("jobtracker.manage_members", (Job, "slug", "slug"))
def job_support_team_draw(request, slug, pk):
    """Cash-out (draw down) budgeted support hours for a timesheet period.

    Goes through :func:`create_support_draw`, which refuses to overdraw the
    member's remaining budget."""
    from django.core.exceptions import ValidationError
    from django.utils import timezone
    from ..forms import SupportBudgetDrawForm
    from chaotica_utils.utils import create_support_draw, period_for_date
    from chaotica_utils.utils.support_budget import remaining_hours_for_role
    from django.http import HttpResponseForbidden

    job = get_object_or_404(Job, slug=slug)
    support_role = get_object_or_404(
        JobSupportTeamRole.objects.select_related("user", "job__unit"), pk=pk, job=job
    )
    if not can_cash_out_support_role(request.user, support_role):
        return HttpResponseForbidden()
    data = dict()
    if request.method == "POST":
        form = SupportBudgetDrawForm(request.POST)
        if form.is_valid():
            try:
                draw = create_support_draw(
                    support_role,
                    form.cleaned_data["period_start"],
                    form.cleaned_data["period_end"],
                    form.cleaned_data["hours_drawn"],
                    created_by=request.user,
                )
            except ValidationError as e:
                form.add_error(None, e)
            else:
                log_system_activity(
                    job,
                    support_draw_message(support_role.user, draw),
                    author=request.user,
                )
        data["form_is_valid"] = not form.errors
        if form.errors:
            data["form_errors"] = form.errors
    else:
        p_start, p_end = period_for_date(timezone.now().date())
        initial = {"period_start": p_start, "period_end": p_end}
        remaining = remaining_hours_for_role(support_role)
        if remaining is not None and remaining > 0:
            initial["hours_drawn"] = remaining.quantize(
                Decimal("0.01"), rounding="ROUND_DOWN"
            )
        form = SupportBudgetDrawForm(initial=initial)

    context = {"form": form, "job": job, "instance": support_role}
    data["html_form"] = loader.render_to_string(
        "jobtracker/modals/job_support_team_draw.html", context, request=request
    )
    return JsonResponse(data)


def can_reverse_support_draws(user, job):
    """Who may reverse (delete) a cash-out: job schedulers, support-team
    managers (``manage_members``: Service Delivery / Manager) or unit finance,
    while the job can still be cashed out (reversing on a closed job would
    free budget that can never be drawn again).

    A member may also reverse their *own* cash-out: see
    :func:`can_reverse_support_draw`. Every reversal is in the job's activity
    log."""

    if job.status not in JobStatuses.SUPPORT_DRAWABLE_STATUSES:
        return False
    if user.is_superuser:
        return True
    return (
        user.has_perm("jobtracker.can_schedule_job", job)
        or user.has_perm("jobtracker.can_schedule_job", job.unit)
        or user.has_perm("jobtracker.manage_members", job.unit)
        or user.has_perm("jobtracker.can_view_loaded_costs", job.unit)
    )


def can_reverse_support_draw(user, support_role):
    """Who may reverse a *specific* cash-out: anyone who can reverse the job's
    draws (scheduler / manager / finance), plus the member themselves for their
    own cash-out — while the job can still be cashed out.

    Letting a member undo their own cash-out is deliberate: it's their budget,
    and the reversal is logged in the job's activity either way.
    """
    if support_role.job.status not in JobStatuses.SUPPORT_DRAWABLE_STATUSES:
        return False
    if can_reverse_support_draws(user, support_role.job):
        return True
    return bool(
        getattr(user, "is_authenticated", False)
        and support_role.user_id
        and support_role.user_id == user.id
    )


def can_cash_out_support_role(user, support_role):
    """Who may cash out a support role from the job page (on top of
    ``manage_members``): the member themselves, their managers, or unit
    finance. Scheduling rights alone don't let you draw someone else's
    budget."""
    if user.is_superuser:
        return True
    if support_role.user_id and support_role.user.can_be_managed_by(user):
        return True
    return user.has_perm("jobtracker.can_view_loaded_costs", support_role.job.unit)


def _can_view_support_draws(user, support_role):
    if support_role.user_id and support_role.user.can_be_managed_by(user):
        return True
    return can_reverse_support_draws(user, support_role.job)


def _render_support_draws(request, job, support_role):
    # Hours-only history: cash/LCR columns are deliberately not shown here.
    context = {
        "job": job,
        "instance": support_role,
        "draws": list(support_role.draws.select_related("created_by")),
        "can_reverse": can_reverse_support_draw(request.user, support_role),
    }
    return loader.render_to_string(
        "jobtracker/modals/job_support_team_draws.html", context, request=request
    )


def job_support_team_draws(request, slug, pk):
    """Cash-out history modal for one support role (with reversal actions).

    Visible to the member (and their managers) plus anyone who can reverse."""
    from django.http import HttpResponseForbidden

    if not request.user.is_authenticated:
        return HttpResponseForbidden()
    job = get_object_or_404(Job, slug=slug)
    support_role = get_object_or_404(
        JobSupportTeamRole.objects.select_related("user", "job__unit"), pk=pk, job=job
    )
    if not _can_view_support_draws(request.user, support_role):
        return HttpResponseForbidden()
    return JsonResponse(
        {"html_form": _render_support_draws(request, job, support_role)}
    )


@require_http_methods(["POST"])
def job_support_team_draw_delete(request, slug, pk, draw_pk):
    """Reverse (delete) a single cash-out, returning its value to the budget."""
    from django.http import HttpResponseForbidden

    if not request.user.is_authenticated:
        return HttpResponseForbidden()
    job = get_object_or_404(Job, slug=slug)
    support_role = get_object_or_404(JobSupportTeamRole, pk=pk, job=job)
    draw = get_object_or_404(support_role.draws, pk=draw_pk)
    if not can_reverse_support_draw(request.user, support_role):
        return HttpResponseForbidden()
    with transaction.atomic():
        log_system_activity(
            job,
            "Reversed {user}'s {kind} of {hrs}h ({start} - {end}).".format(
                user=support_role.user,
                kind="burn" if draw.is_burn else "cash-out",
                hrs=fmt_decimal(draw.hours_drawn),
                start=draw.period_start,
                end=draw.period_end,
            ),
            author=request.user,
        )
        draw.delete()
    return JsonResponse({"form_is_valid": True})


@job_permission_required_or_403("jobtracker.can_add_note_job", (Job, "slug", "slug"))
def job_create_note(request, slug):
    job = get_object_or_404(Job, slug=slug)
    if request.method == "POST":
        form = AddNote(request.POST)
        if form.is_valid():
            new_note = form.save(commit=False)
            new_note.content_object = job
            new_note.author = request.user
            new_note.is_system_note = False
            new_note.save()
            return HttpResponseRedirect(
                reverse("job_detail", kwargs={"slug": slug}) + "#notes"
            )
    return HttpResponseBadRequest()


@job_permission_required_or_403("jobtracker.can_update_job", (Job, "slug", "slug"))
def job_link_add(request, slug):
    job = get_object_or_404(Job, slug=slug)
    data = dict()
    if request.method == "POST":
        form = LinkForm(request.POST)
        if form.is_valid():
            link = form.save()
            job.links.add(link)
            log_system_activity(job, "Link added: {}".format(link.title), author=request.user)
            data["form_is_valid"] = True
        else:
            data["form_is_valid"] = False
    else:
        form = LinkForm()
    context = {"job": job, "form": form}
    data["html_form"] = loader.render_to_string(
        "jobtracker/modals/job_link_form.html", context, request=request
    )
    return JsonResponse(data)


@job_permission_required_or_403("jobtracker.can_update_job", (Job, "slug", "slug"))
def job_link_delete(request, slug, pk):
    job = get_object_or_404(Job, slug=slug)
    link = get_object_or_404(Link, pk=pk)
    data = dict()
    if request.method == "POST":
        job.links.remove(link)
        link.delete()
        log_system_activity(job, "Link removed: {}".format(link.title), author=request.user)
        data["form_is_valid"] = True
    context = {"job": job, "link": link}
    data["html_form"] = loader.render_to_string(
        "jobtracker/modals/job_link_delete.html", context, request=request
    )
    return JsonResponse(data)


class JobBaseView(PrefetchRelatedMixin, ChaoticaBaseView, View):
    prefetch_related = ['notes', 'notes__author', 'phases', 'phases__timeslots']
    model = Job
    fields = "__all__"

    def get_success_url(self):
        if "slug" in self.kwargs:
            slug = self.kwargs["slug"]
            return reverse_lazy("job_detail", kwargs={"slug": slug})
        else:
            return reverse_lazy("job_list")

    def get_context_data(self, **kwargs):
        context = super(JobBaseView, self).get_context_data(**kwargs)
        note_form = AddNote()
        context["note_form"] = note_form
        return context


class JobListView(JobBaseView, UserPassesTestMixin, ListView):

    # A site role, or a role in a unit (see can_use_job_list).
    def test_func(self):
        from ..job_visibility import can_use_job_list

        return can_use_job_list(self.request.user)

    def get_queryset(self):
        # Only return jobs with:
        # - permission
        # - isn't deleted
        # - isn't archived
        # get our units
        # (the one job rule, so jobs someone's a guest on are listed too)
        from ..job_visibility import visible_jobs

        return visible_jobs(self.request.user).exclude(status=JobStatuses.ARCHIVED)


class JobDetailView(
    ObjectActivityMixin, JobPermissionRequiredMixin, JobBaseView, DetailView
):
    permission_required = "jobtracker.can_view_jobs"
    return_403 = True
    # Override parent's prefetch_related to avoid conflicts
    prefetch_related = []
    
    def get_object(self, queryset=None):
        # Cache to avoid re-fetching (+ re-running all prefetches) when guardian's
        # check_permissions() calls get_object() before DetailView.get() does.
        if not hasattr(self, '_cached_object'):
            self._cached_object = super().get_object(queryset)
        return self._cached_object

    def get_queryset(self):
        from django.db.models import Prefetch
        from ..models import OrganisationalUnitMember, Phase, TimeSlot

        # Get base queryset without parent's prefetch
        qs = Job.objects.filter(slug=self.kwargs.get('slug')).select_related('client', 'unit', 'support_profile')
        
        # Prefetch unit memberships ordered so .first() doesn't cause extra queries
        unit_membership_qs = OrganisationalUnitMember.objects.select_related('unit').order_by(
            'member__last_name', 'member__first_name'
        )
        
        # Prefetch timeslots with users and their unit memberships
        timeslot_qs = TimeSlot.objects.select_related('user').prefetch_related(
            Prefetch('user__unit_memberships', queryset=unit_membership_qs)
        )
        
        # Prefetch phases with all related data
        phase_qs = Phase.objects.select_related(
            'service', 'report_author', 'project_lead', 'techqa_by', 'presqa_by',
            'job', 'job__client',
        ).prefetch_related(
            Prefetch('timeslots', queryset=timeslot_qs),
            'billing_code_assignments',
            Prefetch('report_author__unit_memberships', queryset=unit_membership_qs),
            Prefetch('project_lead__unit_memberships', queryset=unit_membership_qs),
        )
        
        return qs.prefetch_related(
            'notes', 
            'notes__author', 
            'account_manager', 
            'dep_account_manager', 
            'scoped_by',
            Prefetch('phases', queryset=phase_qs),
        )

    def get_context_data(self, **kwargs):
        context = super(JobDetailView, self).get_context_data(**kwargs)

        scope_inline_form = ScopeInlineForm(instance=context["job"])
        context["scopeInlineForm"] = scope_inline_form

        context["entity_type"] = "Job"
        context["entity_id"] = context["job"].id

        # Support-team budget (read-only computed view). Money/LCR columns are
        # only shown to users with the finance permission on the job's unit.
        job = context["job"]
        context["can_view_loaded_costs"] = can_view_loaded_costs(
            self.request.user, job
        )
        support_budget = job.get_support_budget()
        context["support_budget"] = support_budget
        context["has_support_profiles"] = job.unit.support_profiles.exists()
        context["support_roles"] = job_support_roles(
            job, self.request.user, context["can_view_loaded_costs"], support_budget
        )
        context["phases_missing_code"] = phases_missing_billing_code(job)
        # A guest sees the phases they're on; the rest are listed masked (D13).
        from ..job_visibility import (
            guests_limited_to_their_phases,
            sees_whole_job,
            visible_phases,
        )

        from .visibility import can_audit_visibility

        context["can_audit_visibility"] = can_audit_visibility(self.request.user, job)
        # The bulk phase actions and Add Phase need the job as a whole.
        from ..enums import JobGuestPermissions

        context["can_update_job"] = self.request.user.has_perm(
            "jobtracker.can_update_job", job.unit
        ) or JobGuestPermissions.permits(
            self.request.user, job, ["jobtracker.can_update_job"]
        )
        context["masked_phase_ids"] = set()
        if guests_limited_to_their_phases() and not sees_whole_job(self.request.user, job):
            mine = set(
                visible_phases(self.request.user, job.phases.all()).values_list("pk", flat=True)
            )
            context["masked_phase_ids"] = {
                pk for pk in job.phases.values_list("pk", flat=True) if pk not in mine
            }
            context["phases_missing_code"] = [
                p for p in context["phases_missing_code"] if p.pk in mine
            ]

        return context


class JobCreateView(UnitPermissionRequiredMixin, JobBaseView, CreateView):
    permission_required = "jobtracker.can_add_job"
    return_403 = True
    template_name = "jobtracker/job_form.html"
    form_class = JobForm
    fields = None

    def get_permission_object(self):
        from ..forms import units_user_can_add_jobs_to

        # Any unit will do: the form limits the choice to these.
        return units_user_can_add_jobs_to(self.request.user).first()

    def get_initial(self):
        self.initial.update({"created_by": self.request.user})
        return self.initial

    def get_success_url(self):
        return reverse_lazy("job_detail", kwargs={"slug": self.object.slug})

    def get_form_kwargs(self):
        kwargs = super(JobCreateView, self).get_form_kwargs()
        kwargs.update({"user": self.request.user})
        return kwargs

    def form_valid(self, form):
        form.instance.created_by = self.request.user
        form.instance.save()
        log_system_activity(
            form.instance, "Created Job", author=form.instance.created_by
        )
        return super().form_valid(form)


@job_permission_required_or_403("jobtracker.can_update_job", (Job, "slug", "slug"))
def job_clone(request, slug):
    job = get_object_or_404(Job, slug=slug)
    data = dict()
    if request.method == "POST":
        new_job = Job(
            unit=job.unit,
            client=job.client,
            account_manager=job.account_manager,
            created_by=request.user,
        )

        if request.POST.get("clone_core"):
            new_job.title = job.title
            new_job.overview = job.overview
            new_job.dep_account_manager = job.dep_account_manager
            new_job.primary_client_poc = job.primary_client_poc

        if request.POST.get("clone_financials"):
            new_job.associated_framework = job.associated_framework
            new_job.revenue = job.revenue

        if request.POST.get("clone_risk"):
            new_job.additional_kit_required = job.additional_kit_required
            new_job.kit_sourced_by_client = job.kit_sourced_by_client
            new_job.additional_kit_info = job.additional_kit_info
            new_job.is_restricted = job.is_restricted
            new_job.restricted_detail = job.restricted_detail
            new_job.bespoke_project = job.bespoke_project
            new_job.report_to_third_party = job.report_to_third_party
            new_job.is_time_limited = job.is_time_limited
            new_job.retest_included = job.retest_included
            new_job.technically_complex_test = job.technically_complex_test
            new_job.high_risk = job.high_risk
            new_job.reasons_for_high_risk = job.reasons_for_high_risk

        new_job.save()

        if request.POST.get("clone_financials"):
            from ..models import BillingCodeAssignment

            for assignment in job.billing_code_assignments.all():
                BillingCodeAssignment.objects.create(
                    code=assignment.code,
                    job=new_job,
                    start_date=assignment.start_date,
                    end_date=assignment.end_date,
                    created_by=request.user,
                )

        if request.POST.get("clone_services"):
            new_job.indicative_services.set(job.indicative_services.all())
            new_job.additional_contacts.set(job.additional_contacts.all())

        if request.POST.get("clone_phases"):
            from ..models import Phase as PhaseModel
            from ..enums import PhaseStatuses
            for orig_phase in job.phases.all():
                new_phase = PhaseModel(
                    job=new_job,
                    status=PhaseStatuses.DRAFT,
                    title=orig_phase.title,
                    service=orig_phase.service,
                    description=orig_phase.description,
                    test_target=orig_phase.test_target,
                    comm_reqs=orig_phase.comm_reqs,
                    restrictions=orig_phase.restrictions,
                    scheduling_requirements=orig_phase.scheduling_requirements,
                    prerequisites=orig_phase.prerequisites,
                    delivery_hours=orig_phase.delivery_hours,
                    reporting_hours=orig_phase.reporting_hours,
                    mgmt_hours=orig_phase.mgmt_hours,
                    qa_hours=orig_phase.qa_hours,
                    oversight_hours=orig_phase.oversight_hours,
                    debrief_hours=orig_phase.debrief_hours,
                    contingency_hours=orig_phase.contingency_hours,
                    other_hours=orig_phase.other_hours,
                    number_of_reports=orig_phase.number_of_reports,
                    report_to_be_left_on_client_site=orig_phase.report_to_be_left_on_client_site,
                    is_testing_onsite=orig_phase.is_testing_onsite,
                    is_reporting_onsite=orig_phase.is_reporting_onsite,
                    location=orig_phase.location,
                    linkDeliverable=orig_phase.linkDeliverable,
                    linkReportData=orig_phase.linkReportData,
                    linkTechData=orig_phase.linkTechData,
                )
                new_phase.save()

        # Cross-link the original and the clone as Related links (both directions).
        link_to_clone = Link.objects.create(
            url=ext_reverse(new_job.get_absolute_url()),
            title="{}: {}".format(new_job.id, new_job.title or "Cloned job"),
            linkType=LinkType.LN_RELATED,
        )
        job.links.add(link_to_clone)
        link_to_original = Link.objects.create(
            url=ext_reverse(job.get_absolute_url()),
            title="{}: {}".format(job.id, job.title or "Original job"),
            linkType=LinkType.LN_RELATED,
        )
        new_job.links.add(link_to_original)

        log_system_activity(new_job, "Job cloned from {}".format(job), author=request.user)
        data["form_is_valid"] = True
        data["next"] = new_job.get_absolute_url()
    else:
        context = {"job": job}
        data["html_form"] = loader.render_to_string(
            "jobtracker/modals/job_clone.html", context, request=request
        )
    return JsonResponse(data)


class JobScheduleView(JobPermissionRequiredMixin, JobBaseView, DetailView):
    permission_required = "jobtracker.view_job_schedule"
    return_403 = True
    """ Renders the schedule for the job """
    template_name = "jobtracker/job_schedule.html"

    def get_context_data(self, **kwargs):
        context = super(JobScheduleView, self).get_context_data(**kwargs)
        context["userSelect"] = AssignUserField(viewer=self.request.user)
        context["TimeSlotDeliveryRoles"] = TimeSlotDeliveryRole.CHOICES

        types_in_use = context["job"].get_all_total_scheduled_by_type()
        context["TimeSlotDeliveryRolesInUse"] = types_in_use
        context["scheduled_users"] = context["job"].team_scheduled()
        role_names = dict(TimeSlotDeliveryRole.CHOICES)
        context["delivery_roles_in_use"] = [
            (role_id, role_names[role_id])
            for role_id, hours in types_in_use.items()
            if hours > 0 and role_id != TimeSlotDeliveryRole.NA
        ]
        from .scheduler import get_user_schedule_breakdown, get_schedule_utilisation
        context["user_breakdown"] = get_user_schedule_breakdown(context["job"])
        context["utilisation"] = get_schedule_utilisation(context["job"])
        context["hours_in_day"] = context["job"].get_hours_in_day()
        from ..utils import user_has_unit_perms
        context["sched_readonly"] = not user_has_unit_perms(
            self.request.user, "jobtracker.can_schedule_job", obj=context["job"]
        )
        return context


@job_permission_required_or_403("jobtracker.view_job_schedule", (Job, "slug", "slug"))
def view_job_schedule_util(request, slug):
    from .scheduler import get_schedule_utilisation
    job = get_object_or_404(Job, slug=slug)
    context = {
        "job": job,
        "utilisation": get_schedule_utilisation(job),
    }
    return render(request, "partials/scheduler/schedule_util.html", context)


@job_permission_required_or_403("jobtracker.view_job_schedule", (Job, "slug", "slug"))
def view_job_schedule_user_breakdown(request, slug):
    from .scheduler import get_user_schedule_breakdown
    job = get_object_or_404(Job, slug=slug)
    context = {
        "user_breakdown": get_user_schedule_breakdown(job),
        "hours_in_day": job.get_hours_in_day(),
    }
    return render(request, "partials/scheduler/schedule_user_breakdown.html", context)


@job_permission_required_or_403("jobtracker.view_job_schedule", (Job, "slug", "slug"))
def view_job_team(request, slug):
    from ..selectors.schedule import job_team

    job = get_object_or_404(Job, slug=slug)
    capacity_labels, user_breakdown = job_team(job)
    context = {
        "user_breakdown": user_breakdown,
        "capacity_labels": capacity_labels,
        "hours_in_day": job.get_hours_in_day(),
        "show_phases": True,
    }
    return render(request, "partials/scheduler/team_summary.html", context)


@job_permission_required_or_403("jobtracker.can_view_jobs", (Job, "slug", "slug"))
def view_job_sales(request, slug):
    """Lazy-loaded Sales dashboard partial for the job detail 'Sales' tab.

    Financials are shown to job viewers (``can_view_jobs``); the support-team
    pool money is additionally gated on the finance permission
    (``can_view_loaded_costs``) for the job's unit.
    """
    job = get_object_or_404(Job, slug=slug)
    context = {
        "job": job,
        **job_sales_summary(job),
        "can_view_loaded_costs": can_view_loaded_costs(request.user, job),
    }
    return render(request, "partials/job/widgets/sales_dashboard.html", context)


@job_permission_required_or_403("jobtracker.can_view_jobs", (Job, "slug", "slug"))
def job_set_support_premium(request, slug):
    """Finance-only modal to override (or clear) the job's support-pool premium %.

    Surfaced on the Sales tab for jobs that use a different support rate. Gated
    on the finance permission (``can_view_loaded_costs``) for the job's unit —
    the same rule that lets the apply-profile flow set the premium.
    """
    from ..forms import JobSupportPremiumForm

    job = get_object_or_404(Job, slug=slug)
    if not can_view_loaded_costs(request.user, job):
        return HttpResponseForbidden()

    data = dict()
    if request.method == "POST":
        before = job.support_premium_override
        form = JobSupportPremiumForm(request.POST, instance=job)
        if form.is_valid():
            after = form.cleaned_data.get("support_premium_override")
            form.save()
            if after != before:
                log_system_activity(
                    job,
                    "Support premium override {}.".format(
                        "set to {}%".format(after)
                        if after is not None
                        else "cleared (back to the default rate)"
                    ),
                    author=request.user,
                )
            data["form_is_valid"] = True
        else:
            data["form_is_valid"] = False
            data["form_errors"] = form.errors
    else:
        form = JobSupportPremiumForm(instance=job)

    # Work out what the premium would be if the override were cleared, so the
    # modal can show the fallback rate. Done in-memory; never saved.
    saved_override = job.support_premium_override
    job.support_premium_override = None
    fallback_premium = job.get_effective_premium()
    job.support_premium_override = saved_override

    context = {"job": job, "form": form, "fallback_premium": fallback_premium}
    data["html_form"] = loader.render_to_string(
        "jobtracker/modals/job_support_premium.html", context, request=request
    )
    return JsonResponse(data)


@job_permission_required_or_403("jobtracker.view_job_schedule", (Job, "slug", "slug"))
def job_team_export(request, slug):
    from ..schedule_export import build_team_xlsx
    job = get_object_or_404(Job, slug=slug)
    return build_team_xlsx(job)


@job_permission_required_or_403("jobtracker.view_job_schedule", (Job, "slug", "slug"))
def view_job_schedule_phase_status(request, slug):
    from .scheduler import get_schedule_utilisation
    job = get_object_or_404(Job, slug=slug)
    context = {"job": job, "utilisation": get_schedule_utilisation(job)}
    return render(request, "partials/scheduler/schedule_job_status.html", context)


@job_permission_required_or_403("jobtracker.view_job_schedule", (Job, "slug", "slug"))
def job_schedule_export(request, slug):
    from ..schedule_export import build_schedule_xlsx, job_header_rows
    job = get_object_or_404(Job, slug=slug)
    timeslots = TimeSlot.objects.filter(phase__job=job)
    filename = "schedule-{}".format(job.slug)
    title = "Schedule — {}: {}".format(job.id, job.title)
    return build_schedule_xlsx(
        timeslots, filename, title=title, header_rows=job_header_rows(job)
    )


@job_permission_required_or_403("jobtracker.can_update_job", (Job, "slug", "slug"))
def job_update_workflow(request, slug, new_state):
    job = get_object_or_404(Job, slug=slug)
    data = dict()
    new_state_str = None
    try:
        for state in JobStatuses.CHOICES:
            if state[0] == new_state:
                new_state_str = state[1]
        if new_state_str == None:
            raise TypeError()
    except Exception:
        return HttpResponseBadRequest()

    can_proceed = True
    # Reopening (Completed -> Scoping) needs a reason for the audit trail.
    reopening = new_state == JobStatuses.SCOPING and job.status == JobStatuses.COMPLETED
    # Reinstating a lost job (Lost -> Scoping) needs a reason too.
    reinstating = new_state == JobStatuses.SCOPING and job.status == JobStatuses.LOST
    reason = request.POST.get("reason", "").strip() if request.method == "POST" else ""
    reason_error = False

    if reinstating:
        new_state_str = "{} (reinstate)".format(new_state_str)
        if job.can_to_reinstate(request):
            if request.method == "POST":
                if reason:
                    job.to_reinstate(request.user, reason=reason)
                else:
                    reason_error = True
        else:
            can_proceed = False
    elif reopening:
        new_state_str = "{} (reopen)".format(new_state_str)
        if job.can_to_reopen(request):
            if request.method == "POST":
                if reason:
                    job.to_reopen(request.user, reason=reason)
                else:
                    reason_error = True
        else:
            can_proceed = False
    elif new_state == JobStatuses.PENDING_SCOPE:
        if job.can_to_pending_scope(request):
            if request.method == "POST":
                job.to_pending_scope(request.user)
        else:
            can_proceed = False
    elif new_state == JobStatuses.SCOPING:
        if job.can_to_scoping(request):
            if request.method == "POST":
                if not job.scoped_by.all():
                    if request.user.has_perm("can_scope_jobs", job.unit):
                        # No one is defined to scope and we have permission - auto add!
                        job.scoped_by.add(request.user)
                        job.save()
                job.to_scoping(request.user)
        else:
            can_proceed = False
    elif new_state == JobStatuses.SCOPING_ADDITIONAL_INFO_REQUIRED:
        if job.can_to_additional_scope_req(request):
            if request.method == "POST":
                job.to_additional_scope_req(request.user)
        else:
            can_proceed = False
    elif new_state == JobStatuses.PENDING_SCOPING_SIGNOFF:
        if job.can_to_scope_pending_signoff(request):
            if request.method == "POST":
                job.to_scope_pending_signoff(request.user)
        else:
            can_proceed = False
    elif new_state == JobStatuses.SCOPING_COMPLETE:
        if job.can_to_scope_complete(request):
            if request.method == "POST":
                job.to_scope_complete(request.user)
        else:
            can_proceed = False
    elif new_state == JobStatuses.PENDING_START:
        if job.can_to_pending_start(request):
            if request.method == "POST":
                job.to_pending_start(request.user)
        else:
            can_proceed = False
    elif new_state == JobStatuses.IN_PROGRESS:
        if job.can_to_in_progress(request):
            if request.method == "POST":
                job.to_in_progress(request.user)
        else:
            can_proceed = False
    elif new_state == JobStatuses.COMPLETED:
        if job.can_to_complete(request):
            if request.method == "POST":
                job.to_complete(request.user)
        else:
            can_proceed = False
    elif new_state == JobStatuses.LOST:
        if job.can_to_lost(request):
            if request.method == "POST":
                job.to_lost(request.user)
        else:
            can_proceed = False
    elif new_state == JobStatuses.DELETED:
        if job.can_to_delete(request):
            if request.method == "POST":
                job.to_delete(request.user)
        else:
            can_proceed = False
    elif new_state == JobStatuses.ARCHIVED:
        if job.can_to_archive(request):
            if request.method == "POST":
                job.to_archive(request.user)
        else:
            can_proceed = False
    else:
        return HttpResponseBadRequest()

        # sendWebHookStatusAlert(redteam=rt, title="Engagement Status Changed", msg="Engagement "+rt.projectName+" status has changed to: "+str(dict(RTState.choices).get(new_state)))

    if request.method == "POST" and can_proceed and not reason_error:
        job.save()
        data["form_is_valid"] = (
            True  # This is just to play along with the existing code
        )

    tasks = WorkflowTask.objects.filter(
        appliedModel=WorkflowTask.WF_JOB, status=new_state
    )

    # Moving a job to LOST cascades to cancelling its phases, which deletes
    # their scheduled timeslots. Surface how much will be cleared so the UI
    # can make the user explicitly acknowledge it (BUG-006).
    warn_clear_slots = False
    slot_count = 0
    phase_count = 0
    if new_state == JobStatuses.LOST:
        affected_phases = job.phases.filter(
            status__lt=PhaseStatuses.DELIVERED
        ).exclude(status__in=PhaseStatuses.INACTIVE_STATUSES)
        phase_count = affected_phases.count()
        slot_count = TimeSlot.objects.filter(phase__in=affected_phases).count()
        warn_clear_slots = slot_count > 0

    context = {
        "job": job,
        "can_proceed": can_proceed,
        "new_state_str": new_state_str,
        "new_state": new_state,
        "tasks": tasks,
        "warn_clear_slots": warn_clear_slots,
        "slot_count": slot_count,
        "phase_count": phase_count,
        "require_reason": reopening or reinstating,
        "reason_prompt": "Why is this being {}?".format(
            "reinstated" if reinstating else "reopened"
        ),
        "reason": reason,
        "reason_error": reason_error,
    }
    data["html_form"] = loader.render_to_string(
        "jobtracker/modals/job_workflow.html", context, request=request
    )
    return JsonResponse(data)

