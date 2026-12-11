from django.shortcuts import get_object_or_404, redirect, render
from ..selectors.phases import concurrent_phases, phase_missing_billing_code
from django.urls import reverse
from django.http import HttpResponseRedirect, HttpResponseBadRequest, JsonResponse
from django.template import loader
from django.views import View
from django.contrib.auth.decorators import login_required
from django.views.decorators.http import require_http_methods
from django.db.models import Q
from django.contrib import messages
from django.views.generic.detail import DetailView
from django.views.generic.edit import CreateView, DeleteView
from django.urls import reverse_lazy
from chaotica_utils.views import log_system_activity, ChaoticaBaseView
from chaotica_utils.mixins import ObjectActivityMixin
from ..models import Job, Phase, WorkflowTask, Feedback, Link
from ..forms import (
    AddNote,
    AssignUserField,
    PhaseDeliverInlineForm,
    FeedbackForm,
    PhasePresQAInlineForm,
    PhaseScopeFeedbackInlineForm,
    PhaseTechQAInlineForm,
    PhaseForm,
    PhaseDetailsSectionForm,
    PhaseSchedulingSectionForm,
    PhaseHoursSectionForm,
    LinkForm,
)
from ..enums import FeedbackType, PhaseStatuses, TimeSlotDeliveryRole, JobStatuses, LinkType
from .helpers import _process_assign_user
from notifications.utils import AppNotification, send_notifications
from notifications.enums import NotificationTypes
import logging
from django_select2.views import AutoResponseView
from ..decorators import job_permission_required_or_403
from ..mixins import (
    UnitPermissionRequiredMixin,
    JobPermissionRequiredMixin,
    PrefetchRelatedMixin,
)
from chaotica_utils.utils import (
    clean_date,
    ext_reverse,
)


logger = logging.getLogger(__name__)


@job_permission_required_or_403(
    "jobtracker.can_update_job", (Phase, "slug", "slug")
)
def assign_phase_billingcodes(request, job_slug, slug):
    from ..forms import phase_billingcode_formset
    from .job import _process_assign_billingcodes

    phase = get_object_or_404(Phase, slug=slug, job__slug=job_slug)
    return _process_assign_billingcodes(
        request,
        target=phase,
        formset_cls=phase_billingcode_formset(),
        client=phase.job.client,
        template="modals/assign_phase_billingcodes.html",
        extra_context={"phase": phase, "job": phase.job},
    )


@job_permission_required_or_403("jobtracker.can_update_job", (Phase, "slug", "slug"))
def assign_phase_field(request, job_slug, slug, field):
    valid_fields = ["project_lead", "report_author", "techqa_by", "presqa_by"]
    phase = get_object_or_404(Phase, slug=slug, job__slug=job_slug)
    if field in valid_fields:
        return _process_assign_user(request, phase, field)
    else:
        return HttpResponseBadRequest()


class PhaseBaseView(PrefetchRelatedMixin, ChaoticaBaseView, View):
    prefetch_related = ["timeslots", "notes", "notes__author"]
    model = Phase
    fields = "__all__"
    job_slug = None

    def get_success_url(self):
        if "slug" in self.kwargs:
            slug = self.kwargs["slug"]
            if "job_slug" in self.kwargs:
                job_slug = self.kwargs["job_slug"]
                return reverse_lazy(
                    "phase_detail", kwargs={"job_slug": job_slug, "slug": slug}
                )
        else:
            if "job_slug" in self.kwargs:
                job_slug = self.kwargs["job_slug"]
                return reverse_lazy("job_detail", kwargs={"slug": job_slug})

    def get_context_data(self, **kwargs):
        context = super(PhaseBaseView, self).get_context_data(**kwargs)
        if "job_slug" in self.kwargs:
            context["job"] = get_object_or_404(Job, slug=self.kwargs["job_slug"])

        note_form = AddNote()
        context["note_form"] = note_form

        return context


class PhaseDetailView(
    ObjectActivityMixin, JobPermissionRequiredMixin, PhaseBaseView, DetailView
):
    permission_required = "jobtracker.can_view_jobs"

    def get_context_data(self, **kwargs):
        context = super(PhaseDetailView, self).get_context_data(**kwargs)

        from .visibility import can_audit_visibility

        context["can_audit_visibility"] = can_audit_visibility(
            self.request.user, context["phase"].job
        )
        context["entity_type"] = "Phase"
        context["entity_id"] = context["phase"].id

        feedback_form = None

        if context["phase"].status == PhaseStatuses.IN_PROGRESS:
            feedback_form = PhaseScopeFeedbackInlineForm(instance=context["phase"])

        if context["phase"].status == PhaseStatuses.QA_TECH:
            feedback_form = PhaseTechQAInlineForm(instance=context["phase"])

        if context["phase"].status == PhaseStatuses.QA_PRES:
            feedback_form = PhasePresQAInlineForm(instance=context["phase"])

        context["feedback_form"] = feedback_form

        phase = context["phase"]
        context["concurrent_phases"] = concurrent_phases(phase)
        context["missing_billing_code"] = phase_missing_billing_code(phase)

        # Deliverable links + report metadata stay editable In Progress → Delivered.
        context["can_edit_deliverables"] = (
            phase.status in PhaseStatuses.DELIVERABLE_EDITABLE_STATUSES
        )
        if context["can_edit_deliverables"]:
            context["phase_deliver_inline_form"] = PhaseDeliverInlineForm(
                instance=phase
            )
        # Whether the status permits editing the general phase fields at all
        # (drives the section-edit pencils on the detail cards).
        context["can_edit_phase_fields"] = bool(
            PhaseStatuses.CHANGEABLE_FIELDS[phase.status][1]
        )

        # Scoping tab: the service's template (if any), the answers captured on
        # this phase, and the last applied result.
        data = phase.data or {}
        template = phase.service.scoping_template if phase.service_id else None
        context["scoping_template"] = template
        context["scoping_answers"] = data.get("scoping_answers") or {}
        context["scoping_result"] = data.get("scoping_result") or None
        context["scoping_justification"] = data.get("scoping_justification") or []
        context["can_edit_scoping"] = self._scoping_hours_editable(phase)

        return context

    @staticmethod
    def _scoping_hours_editable(phase):
        """Scoping may write delivery/reporting hours only while those hours are
        still editable for the phase's status (same lock as PhaseForm)."""
        changeable = PhaseStatuses.CHANGEABLE_FIELDS[phase.status][1]
        return "delivery_hours" in changeable and "reporting_hours" in changeable


class PhaseCreateView(UnitPermissionRequiredMixin, PhaseBaseView, CreateView):
    permission_required = "jobtracker.can_add_phases"
    return_403 = True
    form_class = PhaseForm
    template_name = "jobtracker/phase_form.html"
    fields = None

    def get_permission_object(self):
        if "job_slug" in self.kwargs:
            job = get_object_or_404(Job, slug=self.kwargs["job_slug"])
            return job.unit
        return None

    def dispatch(self, request, *args, **kwargs):
        # The job must be in a stage that takes new phases — checked for POST
        # as well as GET so the form can't be submitted directly.
        if "job_slug" in self.kwargs:
            job = get_object_or_404(Job, slug=self.kwargs["job_slug"])
            if job.new_phase_block_reason():
                return HttpResponseBadRequest(job.new_phase_block_reason())

        return super().dispatch(request, *args, **kwargs)

    def form_valid(self, form):
        from django.db import transaction

        # Serialise concurrent adds for the same job (select_for_update on the
        # job row) and never let a stale/edited phase_number collide with an
        # existing one — PhaseForm excludes ``job`` so the form's unique_together
        # check can't catch it, which otherwise surfaced as an IntegrityError.
        with transaction.atomic():
            job = Job.objects.select_for_update().get(slug=self.kwargs["job_slug"])
            form.instance.job = job
            taken = set(job.phases.values_list("phase_number", flat=True))
            submitted = form.instance.phase_number
            if not submitted or submitted in taken:
                form.instance.phase_number = (max(taken) + 1) if taken else 1
                if submitted and submitted in taken:
                    messages.info(
                        self.request,
                        "Phase number {} was already in use; this phase was "
                        "numbered {} instead.".format(
                            submitted, form.instance.phase_number
                        ),
                    )
            form.instance.save()
        log_system_activity(form.instance, "Created")
        return super(PhaseCreateView, self).form_valid(form)

    def get_form_kwargs(self):
        kwargs = super(PhaseCreateView, self).get_form_kwargs()
        if "job_slug" in self.kwargs:
            kwargs["job"] = get_object_or_404(Job, slug=self.kwargs["job_slug"])
        return kwargs


@job_permission_required_or_403(
    "jobtracker.can_refire_notifications_job", (Phase, "slug", "slug")
)
def phase_refire_notifications(request, job_slug, slug):
    job = get_object_or_404(Job, slug=job_slug)
    phase = get_object_or_404(Phase, job=job, slug=slug)
    phase.refire_status_notification()
    return HttpResponseRedirect(
        reverse("phase_detail", kwargs={"job_slug": job_slug, "slug": slug})
    )


@job_permission_required_or_403("jobtracker.can_update_job", (Phase, "slug", "slug"))
def phase_update_dates(request, job_slug, slug):
    job = get_object_or_404(Job, slug=job_slug)
    phase = get_object_or_404(Phase, job=job, slug=slug)
    phase.save()
    messages.info(request, "Dates updated based on schedule")

    return HttpResponseRedirect(
        reverse("phase_detail", kwargs={"job_slug": job_slug, "slug": slug})
    )


@job_permission_required_or_403("jobtracker.can_add_note_job", (Phase, "slug", "slug"))
def phase_create_note(request, job_slug, slug):
    job = get_object_or_404(Job, slug=job_slug)
    phase = get_object_or_404(Phase, job=job, slug=slug)
    if request.method == "POST":
        form = AddNote(request.POST)
        if form.is_valid():
            new_note = form.save(commit=False)
            new_note.content_object = phase
            new_note.author = request.user
            new_note.is_system_note = False
            new_note.save()
            # Lets send a notification to everyone except us
            email_template = "emails/phase_content.html"

            notification = AppNotification(
                notification_type=NotificationTypes.PHASE_NEW_NOTE,
                title=f"{phase}: Note added to phase",
                message=f"A note has been added: {new_note.content}",
                email_template=email_template,
                link=phase.get_absolute_url() + "#notes",
                entity_type=phase.__class__.__name__,
                entity_id=phase.pk,
                metadata={
                    "phase": phase,
                }
            )
            send_notifications(notification)

            return HttpResponseRedirect(
                reverse("phase_detail", kwargs={"job_slug": job_slug, "slug": slug})
                + "#notes"
            )
    return HttpResponseBadRequest()


@job_permission_required_or_403("jobtracker.can_update_job", (Phase, "slug", "slug"))
def phase_link_add(request, job_slug, slug):
    job = get_object_or_404(Job, slug=job_slug)
    phase = get_object_or_404(Phase, job=job, slug=slug)
    data = dict()
    if request.method == "POST":
        form = LinkForm(request.POST)
        if form.is_valid():
            link = form.save()
            phase.links.add(link)
            log_system_activity(phase, "Link added: {}".format(link.title), author=request.user)
            data["form_is_valid"] = True
        else:
            data["form_is_valid"] = False
    else:
        form = LinkForm()
    context = {"job": job, "phase": phase, "form": form}
    data["html_form"] = loader.render_to_string(
        "jobtracker/modals/phase_link_form.html", context, request=request
    )
    return JsonResponse(data)


@job_permission_required_or_403("jobtracker.can_update_job", (Phase, "slug", "slug"))
def phase_link_delete(request, job_slug, slug, pk):
    job = get_object_or_404(Job, slug=job_slug)
    phase = get_object_or_404(Phase, job=job, slug=slug)
    link = get_object_or_404(Link, pk=pk)
    data = dict()
    if request.method == "POST":
        phase.links.remove(link)
        link.delete()
        log_system_activity(phase, "Link removed: {}".format(link.title), author=request.user)
        data["form_is_valid"] = True
    context = {"job": job, "phase": phase, "link": link}
    data["html_form"] = loader.render_to_string(
        "jobtracker/modals/phase_link_delete.html", context, request=request
    )
    return JsonResponse(data)


@job_permission_required_or_403("jobtracker.can_update_job", (Phase, "slug", "slug"))
def phase_clone(request, job_slug, slug):
    job = get_object_or_404(Job, slug=job_slug)
    phase = get_object_or_404(Phase, job=job, slug=slug)
    data = dict()
    blocked = job.new_phase_block_reason()
    if request.method == "POST" and not blocked:
        new_phase = Phase(job=job, status=PhaseStatuses.DRAFT)

        if request.POST.get("clone_identity"):
            new_phase.title = phase.title
            new_phase.service = phase.service

        if request.POST.get("clone_scope_text"):
            new_phase.description = phase.description
            new_phase.test_target = phase.test_target
            new_phase.comm_reqs = phase.comm_reqs
            new_phase.restrictions = phase.restrictions
            new_phase.scheduling_requirements = phase.scheduling_requirements
            new_phase.prerequisites = phase.prerequisites

        if request.POST.get("clone_hours"):
            new_phase.delivery_hours = phase.delivery_hours
            new_phase.reporting_hours = phase.reporting_hours
            new_phase.mgmt_hours = phase.mgmt_hours
            new_phase.qa_hours = phase.qa_hours
            new_phase.oversight_hours = phase.oversight_hours
            new_phase.debrief_hours = phase.debrief_hours
            new_phase.contingency_hours = phase.contingency_hours
            new_phase.other_hours = phase.other_hours

        if request.POST.get("clone_dates"):
            new_phase.desired_start_date = phase.desired_start_date
            new_phase.desired_delivery_date = phase.desired_delivery_date
            new_phase.due_to_techqa_set = phase.due_to_techqa_set
            new_phase.due_to_presqa_set = phase.due_to_presqa_set

        if request.POST.get("clone_config"):
            new_phase.number_of_reports = phase.number_of_reports
            new_phase.report_to_be_left_on_client_site = phase.report_to_be_left_on_client_site
            new_phase.is_testing_onsite = phase.is_testing_onsite
            new_phase.is_reporting_onsite = phase.is_reporting_onsite
            new_phase.location = phase.location

        if request.POST.get("clone_links"):
            new_phase.linkDeliverable = phase.linkDeliverable
            new_phase.linkReportData = phase.linkReportData
            new_phase.linkTechData = phase.linkTechData

        new_phase.save()

        # Cross-link the original and the clone as Related links (both directions).
        link_to_clone = Link.objects.create(
            url=ext_reverse(new_phase.get_absolute_url()),
            title="{}: {}".format(new_phase.get_id(), new_phase.title or "Cloned phase"),
            linkType=LinkType.LN_RELATED,
        )
        phase.links.add(link_to_clone)
        link_to_original = Link.objects.create(
            url=ext_reverse(phase.get_absolute_url()),
            title="{}: {}".format(phase.get_id(), phase.title or "Original phase"),
            linkType=LinkType.LN_RELATED,
        )
        new_phase.links.add(link_to_original)

        log_system_activity(new_phase, "Phase cloned from {}".format(phase), author=request.user)
        data["form_is_valid"] = True
        data["next"] = new_phase.get_absolute_url()
    else:
        context = {"job": job, "phase": phase, "blocked_reason": blocked}
        data["form_is_valid"] = False
        data["html_form"] = loader.render_to_string(
            "jobtracker/modals/phase_clone.html", context, request=request
        )
    return JsonResponse(data)


@job_permission_required_or_403("jobtracker.view_job_schedule", (Phase, "slug", "slug"))
def phase_schedule_export(request, job_slug, slug):
    from ..schedule_export import build_schedule_xlsx, phase_header_rows
    from ..models import TimeSlot
    job = get_object_or_404(Job, slug=job_slug)
    phase = get_object_or_404(Phase, job=job, slug=slug)
    timeslots = TimeSlot.objects.filter(phase=phase)
    filename = "schedule-{}-{}".format(job.slug, phase.slug)
    title = "Schedule — {}: {}".format(phase.get_id(), phase.title)
    return build_schedule_xlsx(
        timeslots, filename, title=title, header_rows=phase_header_rows(phase)
    )


class PhaseScheduleView(JobPermissionRequiredMixin, PhaseBaseView, DetailView):
    """Renders the schedule for the job"""

    template_name = "jobtracker/phase_schedule.html"
    permission_required = "jobtracker.view_job_schedule"

    def get_context_data(self, **kwargs):
        context = super(PhaseScheduleView, self).get_context_data(**kwargs)
        context["userSelect"] = AssignUserField(viewer=self.request.user)
        context["TimeSlotDeliveryRoles"] = TimeSlotDeliveryRole.CHOICES
        context["earliest_scheduled_date"] = context["phase"].earliest_scheduled_date()

        types_in_use = context["phase"].get_all_total_scheduled_by_type()
        context["TimeSlotDeliveryRolesInUse"] = types_in_use
        context["scheduled_users"] = context["phase"].team_scheduled()
        role_names = dict(TimeSlotDeliveryRole.CHOICES)
        context["delivery_roles_in_use"] = [
            (role_id, role_names[role_id])
            for role_id, hours in types_in_use.items()
            if hours > 0 and role_id != TimeSlotDeliveryRole.NA
        ]
        from .scheduler import get_user_schedule_breakdown, get_schedule_utilisation
        context["user_breakdown"] = get_user_schedule_breakdown(
            context["job"], context["phase"]
        )
        context["utilisation"] = get_schedule_utilisation(context["job"], context["phase"])
        context["hours_in_day"] = context["phase"].get_hours_in_day()
        from ..utils import user_has_unit_perms
        context["sched_readonly"] = not user_has_unit_perms(
            self.request.user, "jobtracker.can_schedule_job", obj=context["phase"]
        )
        # Scheduling Assistant: is the phase's schedule still a draft (tentative)?
        context["schedule_is_confirmed"] = (
            context["phase"].status >= PhaseStatuses.SCHEDULED_CONFIRMED
        )
        return context


@job_permission_required_or_403("jobtracker.view_job_schedule", (Phase, "slug", "slug"))
def view_phase_schedule_user_breakdown(request, job_slug, slug):
    from .scheduler import get_user_schedule_breakdown
    job = get_object_or_404(Job, slug=job_slug)
    phase = get_object_or_404(Phase, job=job, slug=slug)
    context = {
        "user_breakdown": get_user_schedule_breakdown(job, phase),
        "hours_in_day": phase.get_hours_in_day(),
    }
    return render(request, "partials/scheduler/schedule_user_breakdown.html", context)


@job_permission_required_or_403("jobtracker.view_job_schedule", (Phase, "slug", "slug"))
def view_phase_team(request, job_slug, slug):
    from ..selectors.schedule import phase_team

    job = get_object_or_404(Job, slug=job_slug)
    phase = get_object_or_404(Phase, job=job, slug=slug)
    capacity_labels, user_breakdown = phase_team(phase)
    context = {
        "user_breakdown": user_breakdown,
        "capacity_labels": capacity_labels,
        "hours_in_day": phase.get_hours_in_day(),
    }
    return render(request, "partials/scheduler/team_summary.html", context)


@job_permission_required_or_403("jobtracker.view_job_schedule", (Phase, "slug", "slug"))
def phase_team_export(request, job_slug, slug):
    from ..schedule_export import build_team_xlsx
    job = get_object_or_404(Job, slug=job_slug)
    phase = get_object_or_404(Phase, job=job, slug=slug)
    return build_team_xlsx(job, phase)


@job_permission_required_or_403("jobtracker.view_job_schedule", (Phase, "slug", "slug"))
def view_phase_schedule_util(request, job_slug, slug):
    from .scheduler import get_schedule_utilisation
    job = get_object_or_404(Job, slug=job_slug)
    phase = get_object_or_404(Phase, job=job, slug=slug)
    context = {
        "phase": phase,
        "job": job,
        "utilisation": get_schedule_utilisation(job, phase),
    }
    return render(request, "partials/scheduler/schedule_util.html", context)


# --------------------------------------------------------------------------- #
# Focused phase edit page                                                        #
# --------------------------------------------------------------------------- #

def _phase_section_defs():
    """Ordered sections for the focused phase editor.

    Each entry: (key, label, form class, inner-template-or-None, editable(phase)).
    ``editable`` decides whether the section's Save is offered for the phase's
    status (fields are also disabled by the forms themselves when locked).
    """
    def fields_editable(phase):
        return bool(PhaseStatuses.CHANGEABLE_FIELDS[phase.status][1])

    # Deliverables are edited inline on their own detail tab (phase_edit_delivery),
    # not here, so they stay a quick, frequent edit during delivery.
    return [
        ("details", "Details", PhaseDetailsSectionForm, None, fields_editable),
        ("scheduling", "Scheduling", PhaseSchedulingSectionForm, None, fields_editable),
        (
            "hours", "Scoped Hours", PhaseHoursSectionForm,
            "partials/phase/forms/scoping_panel.html", fields_editable,
        ),
    ]


@job_permission_required_or_403("jobtracker.can_update_job", (Phase, "slug", "slug"))
def phase_edit(request, job_slug, slug):
    """Focused, single-page phase editor with a left section nav.

    One surface for all phase editing (Details, Scheduling, Scoped Hours,
    Deliverables). Each section is its own form (reusing the per-section
    ModelForms) and saves independently via a hidden ``section`` field; on save
    we return to this page on the same section. Replaces the old full-page
    PhaseUpdateView and the per-card edit modals.
    """
    job = get_object_or_404(Job, slug=job_slug)
    phase = get_object_or_404(Phase, job=job, slug=slug)
    defs = _phase_section_defs()
    posted = request.POST.get("section") if request.method == "POST" else None

    sections = []
    active = request.GET.get("section") or posted or defs[0][0]
    for key, label, form_cls, inner, editable_fn in defs:
        editable = editable_fn(phase)
        if request.method == "POST" and key == posted:
            if not editable:
                return HttpResponseBadRequest(
                    "This section is locked in the phase's current status."
                )
            form = form_cls(request.POST, instance=phase)
            if form.is_valid():
                form.save()
                if form.changed_data:
                    log_system_activity(
                        phase,
                        "{} edited ({})".format(label, ", ".join(form.changed_data)),
                        author=request.user,
                    )
                messages.success(request, "{} saved.".format(label))
                return HttpResponseRedirect(
                    reverse(
                        "phase_edit", kwargs={"job_slug": job_slug, "slug": slug}
                    )
                    + "?section={}".format(key)
                )
            active = key  # re-show this (invalid) section
        else:
            form = form_cls(instance=phase)
        sections.append(
            {
                "key": key,
                "label": label,
                "form": form,
                "inner": inner,
                "editable": editable,
            }
        )

    if active not in {s["key"] for s in sections}:
        active = sections[0]["key"]

    from django import forms as djforms

    media = djforms.Media()
    for s in sections:
        media = media + s["form"].media

    return render(
        request,
        "jobtracker/phase_edit.html",
        {
            "job": job,
            "phase": phase,
            "sections": sections,
            "active_section": active,
            "form_media": media,
        },
    )


def _phase_scoping_template(phase):
    """The scoping template attached to the phase's service, or None."""
    if not phase.service_id:
        return None
    return phase.service.scoping_template


@job_permission_required_or_403("jobtracker.can_update_job", (Phase, "slug", "slug"))
def phase_scoping_calc(request, job_slug, slug):
    """Live-evaluate the phase's service scoping template against posted answers.

    Mirrors ``views_scoping.scoping_template_calc`` but keys off the phase's
    service template rather than a template slug. Returns the engine result dict
    as JSON for the Scoping tab's live preview.
    """
    import json

    from ..scoping_engine import evaluate

    phase = get_object_or_404(Phase, slug=slug, job__slug=job_slug)
    template = _phase_scoping_template(phase)
    if template is None:
        return JsonResponse(
            {"errors": ["No scoping template attached to this service."]}, status=400
        )
    try:
        answers = json.loads(request.body.decode("utf-8") or "{}").get("answers", {})
    except (ValueError, AttributeError):
        answers = {}
    return JsonResponse(evaluate(template, answers))


@job_permission_required_or_403("jobtracker.can_update_job", (Phase, "slug", "slug"))
def phase_scoping_update(request, job_slug, slug):
    """Save scoping answers onto the phase; optionally apply them to hours.

    POST ``answers`` (JSON or form fields) is stored in
    ``phase.data['scoping_answers']``. With ``apply=1`` the engine is run and the
    resulting delivery/reporting hours are written onto the phase, with the
    justification/errors stored in ``phase.data``. Applying to hours is only
    permitted while those hours are editable for the phase's status.
    """
    import json

    from ..scoping_engine import evaluate

    job = get_object_or_404(Job, slug=job_slug)
    phase = get_object_or_404(Phase, job=job, slug=slug)
    template = _phase_scoping_template(phase)

    if request.method != "POST":
        return HttpResponseBadRequest()
    if template is None:
        return HttpResponseBadRequest("No scoping template attached to this service.")

    # Answers may arrive as a JSON body (live panel) or posted form fields.
    answers = {}
    if request.content_type and "application/json" in request.content_type:
        try:
            answers = json.loads(request.body.decode("utf-8") or "{}").get(
                "answers", {}
            )
        except (ValueError, AttributeError):
            answers = {}
        apply = bool(json.loads(request.body.decode("utf-8") or "{}").get("apply"))
    else:
        for field in template.fields.all():
            if field.slug in request.POST:
                answers[field.slug] = request.POST.get(field.slug)
        apply = request.POST.get("apply") in ("1", "true", "on", "True")

    data = dict(phase.data or {})
    data["scoping_answers"] = answers

    result = None
    if apply:
        changeable = PhaseStatuses.CHANGEABLE_FIELDS[phase.status][1]
        if "delivery_hours" not in changeable or "reporting_hours" not in changeable:
            return HttpResponseBadRequest(
                "Phase hours are locked in this status and can't be set from scoping."
            )
        result = evaluate(template, answers)
        if not result["errors"]:
            phase.delivery_hours = result["delivery_hours"]
            phase.reporting_hours = result["reporting_hours"]
        data["scoping_result"] = result
        data["scoping_justification"] = result["justification"]
        data["scoping_errors"] = result["errors"]

    phase.data = data
    phase.save()

    detail = "applied to hours" if (apply and result and not result["errors"]) else "saved"
    log_system_activity(
        phase, "Scoping answers {}".format(detail), author=request.user
    )

    if request.headers.get("x-requested-with") == "XMLHttpRequest" or (
        request.content_type and "application/json" in request.content_type
    ):
        return JsonResponse(
            {"form_is_valid": True, "result": result}
        )
    return HttpResponseRedirect(
        reverse("phase_detail", kwargs={"job_slug": job_slug, "slug": slug})
        + "#scoping"
    )


@job_permission_required_or_403("jobtracker.can_update_job", (Phase, "slug", "slug"))
def phase_edit_delivery(request, job_slug, slug):
    """Inline save of the Deliverables tab (links + report metadata + target
    dates). Rendered inline on the phase detail page; POST saves and returns to
    the Deliverables tab. Editable from In Progress through Delivered only."""
    job = get_object_or_404(Job, slug=job_slug)
    phase = get_object_or_404(Phase, job=job, slug=slug)
    back = (
        reverse("phase_detail", kwargs={"job_slug": job_slug, "slug": slug})
        + "#deliverables"
    )
    if phase.status not in PhaseStatuses.DELIVERABLE_EDITABLE_STATUSES:
        return HttpResponseBadRequest(
            "Deliverables can't be edited in this phase status."
        )
    if request.method == "POST":
        form = PhaseDeliverInlineForm(request.POST, instance=phase)
        if form.is_valid():
            form.save()
            if form.changed_data:
                log_system_activity(
                    phase,
                    "Deliverables edited ({})".format(", ".join(form.changed_data)),
                    author=request.user,
                )
            messages.success(request, "Deliverables saved.")
        else:
            messages.error(
                request,
                "Deliverables not saved — check the links are valid URLs.",
            )
    return HttpResponseRedirect(back)


@login_required
@require_http_methods(["GET", "POST"])
def phase_feedback_edit(request, job_slug, slug, pk):
    # Only the author may change their own feedback.
    feedback = get_object_or_404(
        Feedback, pk=pk, phase__slug=slug, phase__job__slug=job_slug, author=request.user
    )

    data = dict()
    if request.method == "POST":
        form = FeedbackForm(request.POST, instance=feedback)
        if form.is_valid():
            form.save()
            data["form_is_valid"] = True
        else:
            data["form_is_valid"] = False
    else:
        form = FeedbackForm(instance=feedback)

    context = {"form": form}
    data["html_form"] = loader.render_to_string(
        "jobtracker/modals/feedback_form.html", context, request=request
    )
    return JsonResponse(data)


@login_required
@require_http_methods(["GET", "POST"])
def phase_feedback_delete(request, job_slug, slug, pk):
    # Only the author may change their own feedback.
    feedback = get_object_or_404(
        Feedback, pk=pk, phase__slug=slug, phase__job__slug=job_slug, author=request.user
    )
    context = {}

    data = dict()
    if request.method == "POST":
        feedback.delete()
        data["form_is_valid"] = True
    else:
        form = FeedbackForm(instance=feedback)
        context = {"form": form}

    data["html_form"] = loader.render_to_string(
        "jobtracker/modals/feedback_form_delete.html", context, request=request
    )
    return JsonResponse(data)


@job_permission_required_or_403("jobtracker.can_tqa_jobs", (Phase, "slug", "slug"))
def phase_feedback_techqa(request, job_slug, slug):
    job = get_object_or_404(Job, slug=job_slug)
    phase = get_object_or_404(Phase, job=job, slug=slug)

    data = dict()
    if request.method == "POST":
        form = FeedbackForm(request.POST)
        if form.is_valid():
            feedback = form.save(commit=False)
            feedback.author = request.user
            feedback.phase = phase
            feedback.feedbackType = FeedbackType.TECH
            feedback.save()
            data["form_is_valid"] = True
        else:
            data["form_is_valid"] = False
    else:
        form = FeedbackForm()

    context = {"form": form}
    data["html_form"] = loader.render_to_string(
        "jobtracker/modals/feedback_form.html", context, request=request
    )
    return JsonResponse(data)


@job_permission_required_or_403("jobtracker.can_pqa_jobs", (Phase, "slug", "slug"))
def phase_feedback_presqa(request, job_slug, slug):
    job = get_object_or_404(Job, slug=job_slug)
    phase = get_object_or_404(Phase, job=job, slug=slug)

    data = dict()
    if request.method == "POST":
        form = FeedbackForm(request.POST)
        if form.is_valid():
            feedback = form.save(commit=False)
            feedback.author = request.user
            feedback.phase = phase
            feedback.feedbackType = FeedbackType.PRES
            feedback.save()
            data["form_is_valid"] = True
        else:
            data["form_is_valid"] = False
    else:
        form = FeedbackForm()

    context = {"form": form}
    data["html_form"] = loader.render_to_string(
        "jobtracker/modals/feedback_form.html", context, request=request
    )
    return JsonResponse(data)


@job_permission_required_or_403("jobtracker.can_update_job", (Phase, "slug", "slug"))
def phase_feedback_scope(request, job_slug, slug):
    job = get_object_or_404(Job, slug=job_slug)
    phase = get_object_or_404(Phase, job=job, slug=slug)

    data = dict()
    if request.method == "POST":
        form = FeedbackForm(request.POST)
        if form.is_valid():
            feedback = form.save(commit=False)
            feedback.author = request.user
            feedback.phase = phase
            feedback.feedbackType = FeedbackType.SCOPE
            feedback.save()
            data["form_is_valid"] = True
        else:
            data["form_is_valid"] = False
    else:
        form = FeedbackForm()

    context = {"form": form}
    data["html_form"] = loader.render_to_string(
        "jobtracker/modals/feedback_form.html", context, request=request
    )
    return JsonResponse(data)


@job_permission_required_or_403("jobtracker.can_tqa_jobs", (Phase, "slug", "slug"))
def phase_rating_techqa(request, job_slug, slug):
    job = get_object_or_404(Job, slug=job_slug)
    phase = get_object_or_404(Phase, job=job, slug=slug)

    data = dict()
    if request.method == "POST":
        form = PhaseTechQAInlineForm(request.POST, instance=phase)
        if form.is_valid():
            form.save()
            data["form_is_valid"] = True
            data["changed_data"] = form.changed_data
            rating = phase.techqa_report_rating
            if rating is not None and rating <= 1:
                recipient = None
                if phase.report_author:
                    recipient = phase.report_author.manager or phase.report_author.acting_manager
                if not recipient:
                    recipient = job.account_manager
                if recipient:
                    notification = AppNotification(
                        notification_type=NotificationTypes.PHASE_FEEDBACK,
                        title="Low Tech QA rating on {}: {}".format(
                            phase.title, phase.get_techqa_report_rating_display()
                        ),
                        message="Phase '{}' received a Tech QA rating of '{}'. Please follow up with the author.".format(
                            phase.title, phase.get_techqa_report_rating_display()
                        ),
                        link=phase.get_absolute_url(),
                    )
                    send_notifications(notification, specific_users=recipient)
        else:
            data["form_is_valid"] = False
    else:
        form = PhaseTechQAInlineForm(instance=phase)

    context = {"feedback_form": form}
    data["html_form"] = loader.render_to_string(
        "partials/phase/widgets/feedback.html", context, request=request
    )
    return JsonResponse(data)


@job_permission_required_or_403("jobtracker.can_pqa_jobs", (Phase, "slug", "slug"))
def phase_rating_presqa(request, job_slug, slug):
    job = get_object_or_404(Job, slug=job_slug)
    phase = get_object_or_404(Phase, job=job, slug=slug)

    data = dict()
    if request.method == "POST":
        form = PhasePresQAInlineForm(request.POST, instance=phase)
        if form.is_valid():
            form.save()
            data["form_is_valid"] = True
            data["changed_data"] = form.changed_data
            rating = phase.presqa_report_rating
            if rating is not None and rating <= 1:
                recipient = None
                if phase.report_author:
                    recipient = phase.report_author.manager or phase.report_author.acting_manager
                if not recipient:
                    recipient = job.account_manager
                if recipient:
                    notification = AppNotification(
                        notification_type=NotificationTypes.PHASE_FEEDBACK,
                        title="Low Pres QA rating on {}: {}".format(
                            phase.title, phase.get_presqa_report_rating_display()
                        ),
                        message="Phase '{}' received a Presentation QA rating of '{}'. Please follow up with the author.".format(
                            phase.title, phase.get_presqa_report_rating_display()
                        ),
                        link=phase.get_absolute_url(),
                    )
                    send_notifications(notification, specific_users=recipient)
        else:
            data["form_is_valid"] = False
    else:
        form = PhasePresQAInlineForm(instance=phase)

    context = {"feedback_form": form}
    data["html_form"] = loader.render_to_string(
        "partials/phase/widgets/feedback.html", context, request=request
    )
    return JsonResponse(data)


@job_permission_required_or_403("jobtracker.can_update_job", (Phase, "slug", "slug"))
def phase_rating_scope(request, job_slug, slug):
    job = get_object_or_404(Job, slug=job_slug)
    phase = get_object_or_404(Phase, job=job, slug=slug)

    data = dict()
    if request.method == "POST":
        form = PhaseScopeFeedbackInlineForm(request.POST, instance=phase)
        if form.is_valid():
            form.save()
            data["form_is_valid"] = True
            data["changed_data"] = form.changed_data
        else:
            data["form_is_valid"] = False
    else:
        form = PhaseScopeFeedbackInlineForm(instance=phase)

    context = {"feedback_form": form}
    data["html_form"] = loader.render_to_string(
        "partials/phase/widgets/feedback.html", context, request=request
    )
    return JsonResponse(data)


@job_permission_required_or_403("jobtracker.can_update_job", (Phase, "slug", "slug"))
def phase_update_workflow(request, job_slug, slug, new_state):
    job = get_object_or_404(Job, slug=job_slug)
    phase = get_object_or_404(Phase, job=job, slug=slug)
    data = dict()
    context = {}
    new_state_str = None
    try:
        for state in PhaseStatuses.CHOICES:
            if state[0] == new_state:
                new_state_str = state[1]
        if new_state_str == None:
            raise TypeError()
    except Exception:
        return HttpResponseBadRequest()

    can_proceed = True
    # Reopening (Completed/Delivered -> In Progress) needs a reason for the
    # audit trail; it also reopens a completed parent job.
    reopening = (
        new_state == PhaseStatuses.IN_PROGRESS
        and phase.status in PhaseStatuses.REOPENABLE_STATUSES
    )
    # Reinstating (Cancelled -> Draft, then on to Pending Scheduling if the
    # scope is signed off) needs a reason too.
    reinstating = (
        new_state == PhaseStatuses.DRAFT and phase.status == PhaseStatuses.CANCELLED
    )
    reason = request.POST.get("reason", "").strip() if request.method == "POST" else ""
    reason_error = False

    if reinstating:
        if phase.job.status not in JobStatuses.SCOPING_STATUSES:
            # reinstate() moves it straight on to Pending Scheduling.
            new_state_str = PhaseStatuses.CHOICES[PhaseStatuses.PENDING_SCHED][1]
        new_state_str = "{} (reinstate)".format(new_state_str)
        if phase.can_to_reinstate(request):
            if request.method == "POST":
                if reason:
                    phase.reinstate(request.user, reason=reason)
                else:
                    reason_error = True
        else:
            can_proceed = False
    elif reopening:
        new_state_str = "{} (reopen)".format(new_state_str)
        if phase.can_to_reopen(request):
            if request.method == "POST":
                if reason:
                    phase.to_reopen(request.user, reason=reason)
                else:
                    reason_error = True
        else:
            can_proceed = False
    elif new_state == PhaseStatuses.PENDING_SCHED:
        if phase.can_to_pending_sched(request):
            if request.method == "POST":
                phase.to_pending_sched(request.user)
        else:
            can_proceed = False
    elif new_state == PhaseStatuses.SCHEDULED_TENTATIVE:
        if phase.can_to_sched_tentative(request):
            if request.method == "POST":
                phase.to_sched_tentative(request.user)
        else:
            can_proceed = False
    elif new_state == PhaseStatuses.SCHEDULED_CONFIRMED:
        if phase.can_to_sched_confirmed(request):
            if request.method == "POST":
                phase.to_sched_confirmed(request.user)
        else:
            can_proceed = False
    elif new_state == PhaseStatuses.PRE_CHECKS:
        if phase.can_to_pre_checks(request):
            if request.method == "POST":
                phase.to_pre_checks(request.user)
        else:
            can_proceed = False
    elif new_state == PhaseStatuses.CLIENT_NOT_READY:
        if phase.can_to_not_ready(request):
            if request.method == "POST":
                phase.to_not_ready(request.user)
        else:
            can_proceed = False
    elif new_state == PhaseStatuses.READY_TO_BEGIN:
        if phase.can_to_ready(request):
            if request.method == "POST":
                phase.to_ready(request.user)
            if phase.prerequisites:
                context["fyi"] = "Please be aware of the following pre-requisites:"
                context["fyi_content"] = phase.prerequisites
        else:
            can_proceed = False
    elif new_state == PhaseStatuses.IN_PROGRESS:
        if phase.can_to_in_progress(request):
            if request.method == "POST":
                phase.to_in_progress(request.user)
        else:
            can_proceed = False
    elif new_state == PhaseStatuses.PENDING_TQA:
        if phase.can_to_pending_tech_qa(request):
            if request.method == "POST":
                phase.to_pending_tech_qa(request.user)
            if phase.job.client.specific_reporting_requirements:
                context["fyi"] = (
                    "Please be aware of the following reporting requirements:"
                )
                context["fyi_content"] = (
                    phase.job.client.specific_reporting_requirements
                )
        else:
            can_proceed = False
    elif new_state == PhaseStatuses.QA_TECH:
        if phase.can_to_tech_qa(request):
            if request.method == "POST":
                if request.user != phase.techqa_by:
                    if request.user.has_perm("can_tqa_jobs", phase.job.unit):
                        # We're not the TQA'er but we can... lets overwrite...
                        phase.techqa_by = request.user
                        phase.save()
                    else:
                        return HttpResponseBadRequest()
                phase.to_tech_qa(request.user)
            if phase.job.client.specific_reporting_requirements:
                context["fyi"] = (
                    "Please be aware of the following reporting requirements:"
                )
                context["fyi_content"] = (
                    phase.job.client.specific_reporting_requirements
                )
        else:
            can_proceed = False
    elif new_state == PhaseStatuses.QA_TECH_AUTHOR_UPDATES:
        if phase.can_to_tech_qa_updates(request):
            if request.method == "POST":
                phase.to_tech_qa_updates(request.user)
            if phase.job.client.specific_reporting_requirements:
                context["fyi"] = (
                    "Please be aware of the following reporting requirements:"
                )
                context["fyi_content"] = (
                    phase.job.client.specific_reporting_requirements
                )
        else:
            can_proceed = False
    elif new_state == PhaseStatuses.PENDING_PQA:
        if phase.can_to_pending_pres_qa(request):
            if request.method == "POST":
                phase.to_pending_pres_qa(request.user)
            if phase.job.client.specific_reporting_requirements:
                context["fyi"] = (
                    "Please be aware of the following reporting requirements:"
                )
                context["fyi_content"] = (
                    phase.job.client.specific_reporting_requirements
                )
        else:
            can_proceed = False
    elif new_state == PhaseStatuses.QA_PRES:
        if phase.can_to_pres_qa(request):
            if request.method == "POST":
                if request.user != phase.presqa_by:
                    if request.user.has_perm("can_pqa_jobs", phase.job.unit):
                        # We're not the TQA'er but we can... lets overwrite...
                        phase.presqa_by = request.user
                        phase.save()
                    else:
                        return HttpResponseBadRequest()
                phase.to_pres_qa(request.user)
            if phase.job.client.specific_reporting_requirements:
                context["fyi"] = (
                    "Please be aware of the following reporting requirements:"
                )
                context["fyi_content"] = (
                    phase.job.client.specific_reporting_requirements
                )
        else:
            can_proceed = False
    elif new_state == PhaseStatuses.QA_PRES_AUTHOR_UPDATES:
        if phase.can_to_pres_qa_updates(request):
            if request.method == "POST":
                phase.to_pres_qa_updates(request.user)
            if phase.job.client.specific_reporting_requirements:
                context["fyi"] = (
                    "Please be aware of the following reporting requirements:"
                )
                context["fyi_content"] = (
                    phase.job.client.specific_reporting_requirements
                )
        else:
            can_proceed = False
    elif new_state == PhaseStatuses.COMPLETED:
        if phase.can_to_completed(request):
            if request.method == "POST":
                phase.to_completed(request.user)
        else:
            can_proceed = False
    elif new_state == PhaseStatuses.DELIVERED:
        if phase.can_to_delivered(request):
            if request.method == "POST":
                phase.to_delivered(request.user)
        else:
            can_proceed = False
    elif new_state == PhaseStatuses.CANCELLED:
        if phase.can_to_cancelled(request):
            if request.method == "POST":
                phase.to_cancelled(request.user)
        else:
            can_proceed = False
    elif new_state == PhaseStatuses.POSTPONED:
        if phase.can_to_postponed(request):
            if request.method == "POST":
                phase.to_postponed(request.user)
        else:
            can_proceed = False
    elif new_state == PhaseStatuses.DELETED:
        if phase.can_to_deleted(request):
            if request.method == "POST":
                phase.to_deleted(request.user)
        else:
            can_proceed = False
    elif new_state == PhaseStatuses.ARCHIVED:
        if phase.can_to_archived(request):
            if request.method == "POST":
                phase.to_archived(request.user)
        else:
            can_proceed = False
    else:
        return HttpResponseBadRequest()

        # sendWebHookStatusAlert(redteam=rt, title="Engagement Status Changed", msg="Engagement "+rt.projectName+" status has changed to: "+str(dict(RTState.choices).get(new_state)))

    if request.method == "POST" and can_proceed and not reason_error:
        phase.save()
        data["form_is_valid"] = (
            True  # This is just to play along with the existing code
        )

    tasks = WorkflowTask.objects.filter(
        appliedModel=WorkflowTask.WF_PHASE, status=new_state
    )

    context["job"] = job
    context["phase"] = phase
    context["can_proceed"] = can_proceed
    context["new_state_str"] = new_state_str
    context["new_state"] = new_state
    context["tasks"] = tasks
    context["require_reason"] = reopening or reinstating
    context["reason_prompt"] = "Why is this being {}?".format(
        "reinstated" if reinstating else "reopened"
    )
    context["reason"] = reason
    context["reason_error"] = reason_error
    data["html_form"] = loader.render_to_string(
        "jobtracker/modals/phase_workflow.html", context, request=request
    )
    return JsonResponse(data)


# Bulk workflow: map a target status to the phase's own guard / transition
# methods, so the modal and the executor share one source of truth (and the
# guard's own reasons).
_PHASE_BULK_WORKFLOW = {
    PhaseStatuses.PENDING_SCHED: ("can_to_pending_sched", "to_pending_sched"),
    PhaseStatuses.SCHEDULED_TENTATIVE: ("can_to_sched_tentative", "to_sched_tentative"),
    PhaseStatuses.SCHEDULED_CONFIRMED: ("can_to_sched_confirmed", "to_sched_confirmed"),
    PhaseStatuses.PRE_CHECKS: ("can_to_pre_checks", "to_pre_checks"),
    PhaseStatuses.CLIENT_NOT_READY: ("can_to_not_ready", "to_not_ready"),
    PhaseStatuses.READY_TO_BEGIN: ("can_to_ready", "to_ready"),
    PhaseStatuses.IN_PROGRESS: ("can_to_in_progress", "to_in_progress"),
    PhaseStatuses.PENDING_TQA: ("can_to_pending_tech_qa", "to_pending_tech_qa"),
    PhaseStatuses.QA_TECH: ("can_to_tech_qa", "to_tech_qa"),
    PhaseStatuses.QA_TECH_AUTHOR_UPDATES: ("can_to_tech_qa_updates", "to_tech_qa_updates"),
    PhaseStatuses.PENDING_PQA: ("can_to_pending_pres_qa", "to_pending_pres_qa"),
    PhaseStatuses.QA_PRES: ("can_to_pres_qa", "to_pres_qa"),
    PhaseStatuses.QA_PRES_AUTHOR_UPDATES: ("can_to_pres_qa_updates", "to_pres_qa_updates"),
    PhaseStatuses.COMPLETED: ("can_to_completed", "to_completed"),
    PhaseStatuses.DELIVERED: ("can_to_delivered", "to_delivered"),
    PhaseStatuses.CANCELLED: ("can_to_cancelled", "to_cancelled"),
    PhaseStatuses.POSTPONED: ("can_to_postponed", "to_postponed"),
    PhaseStatuses.DELETED: ("can_to_deleted", "to_deleted"),
    PhaseStatuses.ARCHIVED: ("can_to_archived", "to_archived"),
}


class _ReasonCollector:
    """A stand-in ``request`` that captures the workflow guards' messages instead
    of flashing them, so per-item reasons can be shown in a modal. Carries
    ``user`` for the permission checks those guards run."""

    def __init__(self, user):
        self.user = user
        self._messages = self
        self.errors = []
        self.infos = []

    def add(self, level, message, extra_tags=""):
        if level >= messages.ERROR:
            self.errors.append(str(message))
        else:
            self.infos.append(str(message))


def _phase_transition_check(phase, new_state, user):
    """``(can_proceed, errors, infos)`` for ``phase`` → ``new_state``, reusing
    the model's own ``can_to_*`` guard without flashing anything."""
    can_name, _ = _PHASE_BULK_WORKFLOW[new_state]
    collector = _ReasonCollector(user)
    ok = bool(getattr(phase, can_name)(collector))
    return ok, collector.errors, collector.infos


@job_permission_required_or_403("jobtracker.can_update_job", (Job, "slug", "job_slug"))
def phases_bulk_workflow_modal(request, job_slug, new_state):
    """
    Display modal for bulk workflow status change across all phases in a job.
    Shows which phases can proceed and which cannot.
    """
    job = get_object_or_404(Job, slug=job_slug)
    data = dict()
    context = {}

    if new_state not in _PHASE_BULK_WORKFLOW:
        return HttpResponseBadRequest()
    new_state_str = PhaseStatuses.CHOICES[new_state][1]

    # Share one job instance across phases: avoids an N+1 on phase.job and lets
    # us preview eligibility with a status override (see sign-off below).
    phases = list(job.phases.all())
    for phase in phases:
        phase.job = job

    # Ask 1: confirming the schedule needs the job scoped off. If it's still
    # pending scope sign-off, offer to do that first (when the user is allowed),
    # and preview the phases as if it were signed off so the modal shows what the
    # combined action will do. If they can't sign off, say why.
    confirming = new_state == PhaseStatuses.SCHEDULED_CONFIRMED
    pending_signoff = job.status == JobStatuses.PENDING_SCOPING_SIGNOFF
    offer_signoff = False
    signoff_blockers = []
    signoff_notes = []
    if confirming and pending_signoff:
        collector = _ReasonCollector(request.user)
        offer_signoff = bool(job.can_to_scope_complete(collector))
        signoff_blockers = collector.errors
        signoff_notes = collector.infos

    original_status = job.status
    if offer_signoff:
        job.status = JobStatuses.SCOPING_COMPLETE  # in-memory preview only
    try:
        eligible_phases = []
        ineligible_phases = []
        for phase in phases:
            ok, errors, infos = _phase_transition_check(phase, new_state, request.user)
            phase.blockers = errors
            phase.warnings = infos
            (eligible_phases if ok else ineligible_phases).append(phase)
    finally:
        job.status = original_status

    # Confirming without a billing code is allowed but flagged per phase.
    missing_code_count = 0
    if new_state == PhaseStatuses.SCHEDULED_CONFIRMED and eligible_phases:
        job_coded = job.billing_code_assignments.exists()
        coded_ids = set()
        if not job_coded:
            coded_ids = set(
                job.phases.filter(billing_code_assignments__isnull=False)
                .values_list("pk", flat=True)
            )
        for phase in eligible_phases:
            phase.missing_billing_code = not job_coded and phase.pk not in coded_ids
            if phase.missing_billing_code:
                missing_code_count += 1

    # Get workflow tasks for this state
    tasks = WorkflowTask.objects.filter(
        appliedModel=WorkflowTask.WF_PHASE, status=new_state
    )

    context["missing_code_count"] = missing_code_count
    context["job"] = job
    context["new_state_str"] = new_state_str
    context["new_state"] = new_state
    context["eligible_phases"] = eligible_phases
    context["ineligible_phases"] = ineligible_phases
    context["tasks"] = tasks
    context["has_eligible"] = len(eligible_phases) > 0
    context["confirming"] = confirming
    context["pending_signoff"] = pending_signoff
    context["offer_signoff"] = offer_signoff
    context["signoff_blockers"] = signoff_blockers
    context["signoff_notes"] = signoff_notes

    data["html_form"] = loader.render_to_string(
        "jobtracker/modals/phases_bulk_workflow.html", context, request=request
    )
    return JsonResponse(data)


@job_permission_required_or_403("jobtracker.can_update_job", (Job, "slug", "job_slug"))
def phases_bulk_workflow_execute(request, job_slug, new_state):
    """Execute a bulk workflow status change for the selected phases.

    Returns per-phase reasons for anything that couldn't move, so the UI can
    explain *why* rather than just flashing a count. Optionally signs off the
    job's scope first (Confirm Schedule on a job still pending sign-off)."""
    if request.method != "POST":
        return HttpResponseBadRequest()
    if new_state not in _PHASE_BULK_WORKFLOW:
        return HttpResponseBadRequest()

    job = get_object_or_404(Job, slug=job_slug)
    data = dict()

    phase_ids = request.POST.getlist("phase_ids[]")
    if not phase_ids:
        data["form_is_valid"] = False
        data["error"] = "No phases selected."
        return JsonResponse(data)

    can_name, do_name = _PHASE_BULK_WORKFLOW[new_state]
    new_state_str = PhaseStatuses.CHOICES[new_state][1]
    failures = []
    scope_signed_off = False

    # Ask 1: sign off the scope first when asked and allowed — this is what
    # unblocks confirming phases on a job that's pending scope sign-off. If the
    # sign-off itself can't be done, report that and stop (the phases would all
    # fail the same way otherwise).
    want_signoff = request.POST.get("signoff_scope") in ("on", "1", "true")
    if (
        want_signoff
        and new_state == PhaseStatuses.SCHEDULED_CONFIRMED
        and job.status == JobStatuses.PENDING_SCOPING_SIGNOFF
    ):
        collector = _ReasonCollector(request.user)
        if job.can_to_scope_complete(collector):
            job.to_scope_complete(request.user)
            job.save()
            scope_signed_off = True
        else:
            data["form_is_valid"] = False
            data["scope_signed_off"] = False
            data["success_count"] = 0
            data["new_state_str"] = new_state_str
            data["failures"] = [{
                "label": "Scope sign-off",
                "reasons": collector.errors or ["You can't sign off this scope."],
            }]
            return JsonResponse(data)

    success_count = 0
    for phase_id in phase_ids:
        try:
            phase = Phase.objects.get(id=phase_id, job=job)
        except Phase.DoesNotExist:
            continue
        collector = _ReasonCollector(request.user)
        if getattr(phase, can_name)(collector):
            getattr(phase, do_name)(request.user)
            phase.save()
            success_count += 1
        else:
            failures.append({
                "label": "{}: {}".format(phase.phase_number, phase.title),
                "reasons": collector.errors
                or ["This phase can't move to {}.".format(new_state_str)],
            })

    if success_count:
        messages.success(
            request,
            "Updated {} phase{}.".format(
                success_count, "" if success_count == 1 else "s"
            ),
        )

    data["success_count"] = success_count
    data["scope_signed_off"] = scope_signed_off
    data["new_state_str"] = new_state_str
    data["failures"] = failures
    # Clean run reloads the page; any failure keeps the modal open and explains.
    data["form_is_valid"] = not failures
    return JsonResponse(data)


QA_ELIGIBLE_STATUSES = [
    PhaseStatuses.PENDING_TQA,
    PhaseStatuses.QA_TECH,
    PhaseStatuses.QA_TECH_AUTHOR_UPDATES,
    PhaseStatuses.PENDING_PQA,
    PhaseStatuses.QA_PRES,
    PhaseStatuses.QA_PRES_AUTHOR_UPDATES,
    PhaseStatuses.COMPLETED,
    PhaseStatuses.DELIVERED,
]

# Phases with no reports, or whose report is left on client site, aren't QA'd
# in Chaotica (see Phase.should_do_qa), so QA reviewers can't be logged on them.
QA_NOT_TRACKED_Q = Q(number_of_reports=0) | Q(report_to_be_left_on_client_site=True)


def _bulk_qa_phases(job):
    return job.phases.filter(status__in=QA_ELIGIBLE_STATUSES).exclude(QA_NOT_TRACKED_Q)


@job_permission_required_or_403("jobtracker.can_update_job", (Job, "slug", "job_slug"))
def phases_bulk_qa_modal(request, job_slug):
    job = get_object_or_404(Job, slug=job_slug)
    data = dict()

    phases = _bulk_qa_phases(job)
    techqa_users = job.unit.get_active_members_with_perm("can_tqa_jobs")
    presqa_users = job.unit.get_active_members_with_perm("can_pqa_jobs")

    context = {
        "job": job,
        "phases": phases,
        "techqa_users": techqa_users,
        "presqa_users": presqa_users,
    }
    data["html_form"] = loader.render_to_string(
        "jobtracker/modals/phases_bulk_qa.html", context, request=request
    )
    return JsonResponse(data)


@job_permission_required_or_403("jobtracker.can_update_job", (Job, "slug", "job_slug"))
def phases_bulk_qa_execute(request, job_slug):
    if request.method != "POST":
        return HttpResponseBadRequest()

    job = get_object_or_404(Job, slug=job_slug)
    data = dict()

    phase_ids = request.POST.getlist("phase_ids[]")
    if not phase_ids:
        data["form_is_valid"] = False
        data["error"] = "No phases selected"
        return JsonResponse(data)

    techqa_id = request.POST.get("techqa_by") or None
    presqa_id = request.POST.get("presqa_by") or None

    if not techqa_id and not presqa_id:
        data["form_is_valid"] = False
        data["error"] = "Select at least one QA user to assign"
        return JsonResponse(data)

    from chaotica_utils.models import User as UserModel
    techqa_user = UserModel.objects.get(pk=techqa_id) if techqa_id else None
    presqa_user = UserModel.objects.get(pk=presqa_id) if presqa_id else None

    # Validate the posted assignees against the same QA-capable member sets the
    # modal offers, so a crafted POST can't assign QA to a user who lacks the
    # Tech/Pres QA permission on this job's unit.
    if techqa_user and techqa_user not in set(
        job.unit.get_active_members_with_perm("can_tqa_jobs")
    ):
        data["form_is_valid"] = False
        data["error"] = "Selected Tech QA user can't perform Tech QA for this job."
        return JsonResponse(data)
    if presqa_user and presqa_user not in set(
        job.unit.get_active_members_with_perm("can_pqa_jobs")
    ):
        data["form_is_valid"] = False
        data["error"] = "Selected Pres QA user can't perform Pres QA for this job."
        return JsonResponse(data)

    updated = 0
    for phase_id in phase_ids:
        try:
            phase = _bulk_qa_phases(job).get(id=phase_id)
            if techqa_user:
                phase.techqa_by = techqa_user
            if presqa_user:
                phase.presqa_by = presqa_user
            phase.save()
            updated += 1
        except Phase.DoesNotExist:
            continue

    data["form_is_valid"] = True
    return JsonResponse(data)


# --------------------------------------------------------------------------- #
# Scheduling Assistant                                                          #
# --------------------------------------------------------------------------- #

# GET params that toggle optional ranking signals on/off (skill + availability
# window are always on). Absent entirely => first load => all signals on.
_ASSISTANT_SIGNAL_TOGGLES = {
    "onboarding": "sig_onboarding",
    "history": "sig_history",
    "seniority": "sig_seniority",
    "qualifications": "sig_quals",
    "availability_pct": "sig_avail_pct",
}


def _assistant_weights(request):
    """Build a weights dict from the modal's signal toggles. On first load (no
    toggle params present) every signal keeps its default weight."""
    from ..scheduling_assistant import DEFAULT_WEIGHTS

    weights = dict(DEFAULT_WEIGHTS)
    toggles_present = "toggled" in request.GET or any(
        p in request.GET for p in _ASSISTANT_SIGNAL_TOGGLES.values()
    )
    if toggles_present:
        for key, param in _ASSISTANT_SIGNAL_TOGGLES.items():
            if request.GET.get(param) not in ("1", "on", "true", "True"):
                weights[key] = 0
    return weights, toggles_present


def _assistant_scoped_pool(request):
    """Permission-scoped, optionally filter-narrowed candidate pool (reuses the
    scheduler's SchedulerFilter + _filter_users_on_query)."""
    from ..utils import _filter_users_on_query
    from ..forms import SchedulerFilter

    filter_form = SchedulerFilter(request.GET, user=request.user)
    filter_form.is_valid()  # populates cleaned_data; all fields are optional
    cleaned = filter_form.cleaned_data or {}
    return _filter_users_on_query(request, cleaned), filter_form


def _assistant_signal_states(request, toggles_present):
    """Per-signal on/off state for rendering the modal checkboxes. Before any
    toggle submission every optional signal defaults to on."""
    return {
        key: (not toggles_present) or (request.GET.get(param) in ("1", "on", "true", "True"))
        for key, param in _ASSISTANT_SIGNAL_TOGGLES.items()
    }


def _assistant_int(request, name, default=None):
    try:
        v = request.GET.get(name)
        return int(v) if v not in (None, "") else default
    except (TypeError, ValueError):
        return default


@job_permission_required_or_403("jobtracker.view_job_schedule", (Phase, "slug", "slug"))
def phase_scheduling_assistant(request, job_slug, slug):
    """Suggest ranked people to deliver a phase. Returns an AJAX modal (html_form)
    or, with ?format=json, the raw ranked candidates."""
    from ..scheduling_assistant import (
        rank_candidates_for_phase,
        phase_required_working_days,
        phase_delivery_day_stats,
    )
    import math as _math

    job = get_object_or_404(Job, slug=job_slug)
    phase = get_object_or_404(Phase, job=job, slug=slug)

    pool, filter_form = _assistant_scoped_pool(request)
    weights, toggles_present = _assistant_weights(request)

    # Work with what's left to schedule, not the whole scope: default the planning
    # length to the REMAINING delivery days (scoped − already-scheduled) so the
    # scheduler can "continue" an existing plan.
    stats = phase_delivery_day_stats(phase)
    default_total = max(0, _math.ceil(stats["remaining"])) if stats["remaining"] > 0 else 0

    # A phase is often split across several testers rather than one person for the
    # whole duration. "total_days" is what we're planning now (defaults to the
    # remaining); "people" is how many to split across; each candidate is then
    # ranked on availability for a per-person segment.
    total_days = _assistant_int(request, "total_days")
    if total_days is None:
        total_days = default_total
    people = max(1, _assistant_int(request, "people", 1))
    per_person_days = max(1, -(-max(total_days, 1) // people))  # ceil(total / people)

    candidates = rank_candidates_for_phase(
        phase,
        required_working_days=per_person_days,
        candidate_pool=pool,
        weights=weights,
    )
    required_days = per_person_days

    if request.GET.get("format") == "json":
        return JsonResponse(
            {
                "candidates": [
                    {
                        "id": c.user.pk,
                        "name": str(c.user),
                        "score": c.score,
                        "tier": c.tier,
                        "tier_label": c.tier_label,
                        "earliest_start": c.earliest_start.isoformat() if c.earliest_start else None,
                        "earliest_end": c.earliest_end.isoformat() if c.earliest_end else None,
                        "availability_pct": c.availability_pct,
                        "onboarding_status": c.onboarding_status,
                        "history_count": c.history_count,
                        "on_phase": c.on_phase,
                        "phase_roles": c.phase_roles,
                        "missing_required_quals": c.missing_required_quals,
                        "signals": {
                            n: {
                                "label": s.label if isinstance(s.label, str) else "",
                                "contribution": s.contribution,
                            }
                            for n, s in c.signals.items()
                        },
                    }
                    for c in candidates
                ]
            },
            safe=False,
        )

    data = {
        "html_form": loader.render_to_string(
            "partials/scheduler/scheduling_assistant_modal.html",
            {
                "job": job,
                "phase": phase,
                "service": phase.service,
                "candidates": candidates,
                "required_days": required_days,
                "total_days": total_days,
                "people": people,
                "stats": stats,
                "signal_states": _assistant_signal_states(request, toggles_present),
                "scope": "phase",
                "filter_form": filter_form,
            },
            request=request,
        )
    }
    return JsonResponse(data)


@job_permission_required_or_403("jobtracker.view_job_schedule", (Job, "slug", "slug"))
def job_scheduling_assistant(request, slug):
    """Per-phase team suggestions for a job: each schedulable phase with its own
    ranked candidates, as expandable sections. Actions land on the phase, so no
    ambiguity about who's being booked/assigned where."""
    from ..scheduling_assistant import (
        rank_candidates_for_phase,
        phase_required_working_days,
        phase_delivery_day_stats,
    )
    import math as _math

    job = get_object_or_404(Job, slug=slug)
    pool, filter_form = _assistant_scoped_pool(request)
    weights, toggles_present = _assistant_weights(request)

    # Phases worth staffing: anything not already closed off.
    closed = [
        PhaseStatuses.DELETED,
        PhaseStatuses.ARCHIVED,
        PhaseStatuses.CANCELLED,
        PhaseStatuses.POSTPONED,
        PhaseStatuses.COMPLETED,
        PhaseStatuses.DELIVERED,
    ]
    phases = (
        job.phases.exclude(status__in=closed)
        .select_related("service")
        .order_by("phase_number")
    )

    groups = []
    for phase in phases:
        stats = phase_delivery_day_stats(phase)
        if not phase.service_id:
            groups.append(
                {"phase": phase, "candidates": [], "stats": stats, "has_service": False}
            )
            continue
        remaining = _math.ceil(stats["remaining"]) if stats["remaining"] > 0 else 0
        required = max(1, remaining or phase_required_working_days(phase))
        candidates = rank_candidates_for_phase(
            phase,
            required_working_days=required,
            candidate_pool=pool,
            weights=weights,
        )
        groups.append(
            {
                "phase": phase,
                "candidates": candidates,
                "stats": stats,
                "service": phase.service,
                "required_days": required,
                "has_service": True,
            }
        )

    data = {
        "html_form": loader.render_to_string(
            "partials/scheduler/scheduling_assistant_modal.html",
            {
                "job": job,
                "groups": groups,
                "signal_states": _assistant_signal_states(request, toggles_present),
                "scope": "job",
                "filter_form": filter_form,
            },
            request=request,
        )
    }
    return JsonResponse(data)


@job_permission_required_or_403("jobtracker.can_schedule_job", (Phase, "slug", "slug"))
def phase_assistant_book(request, job_slug, slug):
    """Book one person onto a phase directly from the scheduling assistant.

    Creates a tentative delivery slot with the SAME logic checks as the scheduler
    (no bypass), so the user keeps the suggestions in view instead of detouring
    through the create-slot modal. POST: ``user`` (pk) and either ``mode=window``
    with ``start`` / ``end`` (``YYYY-MM-DD``), or ``mode=phase_start`` with
    ``days``. A blocked booking is reported with its reason, not created.
    """
    from datetime import datetime as _datetime, date as _date
    from django.utils import timezone
    from django.utils.html import strip_tags
    from django.utils.safestring import mark_safe
    from chaotica_utils.models import User
    from ..scheduling_assistant import working_day_end, DEFAULT_BUSINESS_DAYS
    from ..enums import DefaultTimeSlotTypes, TimeSlotDeliveryRole
    from ..models import TimeSlot, TimeSlotType
    from .scheduler import _evaluate_delivery_slot, no_bypass_feedback

    if request.method != "POST":
        return HttpResponseBadRequest()
    job = get_object_or_404(Job, slug=job_slug)
    phase = get_object_or_404(Phase, job=job, slug=slug)
    try:
        user = User.objects.get(pk=int(request.POST.get("user")))
    except (TypeError, ValueError, User.DoesNotExist):
        return JsonResponse({"form_is_valid": False, "reason": "Unknown person."}, status=400)

    today = timezone.now().date()
    business_days = job.unit.businessHours_days or list(DEFAULT_BUSINESS_DAYS)

    def _d(value):
        try:
            return _date.fromisoformat((value or "")[:10])
        except ValueError:
            return None

    if request.POST.get("mode") == "phase_start":
        try:
            days = max(1, int(request.POST.get("days", 1)))
        except (TypeError, ValueError):
            days = 1
        start_date = phase.start_date or today
        if start_date < today:
            start_date = today
        end_date = working_day_end(start_date, days, business_days)
    else:
        start_date = _d(request.POST.get("start"))
        end_date = _d(request.POST.get("end")) or start_date
        if not start_date:
            return JsonResponse(
                {"form_is_valid": False, "reason": "No dates given."}, status=400
            )

    wh = user.get_working_hours()
    start_dt = timezone.make_aware(_datetime.combine(start_date, wh["start"]))
    end_dt = timezone.make_aware(_datetime.combine(end_date, wh["end"]))
    slot = TimeSlot(
        user=user,
        phase=phase,
        slot_type=TimeSlotType.objects.get(pk=DefaultTimeSlotTypes.DELIVERY),
        deliveryRole=TimeSlotDeliveryRole.DELIVERY,
        start=start_dt,
        end=end_dt,
    )
    # Full logic checks, no bypass — same contract as the split-team planner.
    ev = _evaluate_delivery_slot(slot, request, force=False, check_overlaps=True)
    if ev["failed"]:
        detail = no_bypass_feedback(ev.get("feedback"))
        reason = " ".join(strip_tags(detail).split())
        # The check templates are server-rendered (values escaped), so the
        # cleaned HTML is safe to show as-is.
        reason_html = loader.render_to_string(
            "partials/scheduler/assistant_book_blocked.html",
            {
                "person": user.get_full_name(),
                "start": start_date,
                "end": end_date,
                "detail": mark_safe(detail),
                "can_bypass": ev.get("can_bypass"),
            },
            request=request,
        )
        return JsonResponse(
            {
                "form_is_valid": False,
                "blocked": True,
                "reason": reason[:400] or "Blocked by scheduling checks.",
                "reason_html": reason_html,
            }
        )
    slot.save()
    log_system_activity(
        phase,
        "Booked {} ({} - {}) from the scheduling assistant".format(
            user.get_full_name(), start_date, end_date
        ),
        author=request.user,
    )
    return JsonResponse({"form_is_valid": True, "booked": user.get_full_name()})


@job_permission_required_or_403("jobtracker.can_schedule_job", (Phase, "slug", "slug"))
def phase_scheduling_assistant_plan(request, job_slug, slug):
    """Draft a split team for a phase from a set of selected people.

    GET  -> renders the editable planner (coverage model + per-person role/dates).
    POST -> creates the proposed bookings as tentative ("draft") delivery slots.
    """
    from datetime import datetime as _datetime, date as _date
    from django.utils import timezone
    from django.utils.html import strip_tags
    from chaotica_utils.models import User
    from ..scheduling_assistant import (
        build_split_plan,
        working_day_end,
        DEFAULT_BUSINESS_DAYS,
        phase_delivery_day_stats,
    )
    from ..enums import DefaultTimeSlotTypes, TimeSlotDeliveryRole
    from ..models import TimeSlot, TimeSlotType
    from .scheduler import _evaluate_delivery_slot, no_bypass_feedback

    job = get_object_or_404(Job, slug=job_slug)
    phase = get_object_or_404(Phase, job=job, slug=slug)
    business_days = job.unit.businessHours_days or list(DEFAULT_BUSINESS_DAYS)

    coverage = request.GET.get("coverage") or request.POST.get("coverage") or "sequential"
    if coverage not in ("sequential", "parallel"):
        coverage = "sequential"

    if request.method == "POST":
        slot_type = TimeSlotType.objects.get(pk=DefaultTimeSlotTypes.DELIVERY)

        def _rows(name):
            # Accept both "row_user" and jQuery's default "row_user[]" encoding.
            return request.POST.getlist(name) or request.POST.getlist(name + "[]")

        users = _rows("row_user")
        roles = _rows("row_role")
        starts = _rows("row_start")
        days_list = _rows("row_days")

        created, blocked = [], []
        lead_user = author_user = None
        # Create sequentially so each slot's scope check sees the ones already
        # drafted in this batch — this is what surfaces over-scheduling.
        for uid, role, start_s, days_s in zip(users, roles, starts, days_list):
            try:
                user = User.objects.get(pk=int(uid))
                start_date = _date.fromisoformat(start_s)
                days = max(1, int(days_s))
            except (ValueError, User.DoesNotExist):
                continue
            if role in ("lead", "lead_author"):
                lead_user = user
            if role in ("author", "lead_author"):
                author_user = user
            end_date = working_day_end(start_date, days, business_days)
            wh = user.get_working_hours()
            start_dt = timezone.make_aware(_datetime.combine(start_date, wh["start"]))
            end_dt = timezone.make_aware(_datetime.combine(end_date, wh["end"]))
            slot = TimeSlot(
                user=user,
                phase=phase,
                slot_type=slot_type,
                deliveryRole=TimeSlotDeliveryRole.DELIVERY,
                start=start_dt,
                end=end_dt,
            )
            # Run the FULL logic checks with no bypass: any failure (over-scope,
            # overlap, onboarding, framework) blocks that booking. The scheduler
            # must resolve it, not force past it.
            ev = _evaluate_delivery_slot(slot, request, force=False, check_overlaps=True)
            if ev["failed"]:
                reason = strip_tags(no_bypass_feedback(ev["feedback"])).strip()
                reason = " ".join(reason.split())  # collapse whitespace
                blocked.append({"name": user.get_full_name(), "reason": reason[:300]})
                continue
            slot.save()
            created.append(user.get_full_name())

        # Mirror the one-click role assignment: set Lead / Author on the phase.
        role_changes = []
        if lead_user and phase.project_lead_id != lead_user.pk:
            phase.project_lead = lead_user
            role_changes.append("Project Lead")
        if author_user and phase.report_author_id != author_user.pk:
            phase.report_author = author_user
            role_changes.append("Report Author")
        if role_changes:
            phase.save()
            log_system_activity(
                phase,
                "Set {} while drafting a split team".format(", ".join(role_changes)),
                author=request.user,
            )

        summary = "Drafted {} booking{} as tentative.".format(
            len(created), "" if len(created) == 1 else "s"
        )
        if blocked:
            summary += " {} blocked by scheduling checks — resolve and retry.".format(len(blocked))
        return JsonResponse(
            {
                "form_is_valid": bool(created) and not blocked,
                "created": created,
                "blocked": blocked,
                "summary": summary,
            }
        )

    # GET: build the default plan and render the editable planner.
    import math as _math
    user_ids = [int(x) for x in request.GET.get("users", "").split(",") if x.strip().isdigit()]
    stats = phase_delivery_day_stats(phase)
    default_total = max(1, _math.ceil(stats["remaining"])) if stats["remaining"] > 0 else 1
    total_days = _assistant_int(request, "total_days") or default_total
    lead_id = _assistant_int(request, "lead")
    author_id = _assistant_int(request, "author")
    start_str = request.GET.get("start")
    try:
        start_date = _date.fromisoformat(start_str) if start_str else None
    except ValueError:
        start_date = None
    if not start_date:
        start_date = phase.start_date or timezone.now().date()
    if start_date < timezone.now().date():
        start_date = timezone.now().date()

    plan = build_split_plan(
        user_ids=user_ids,
        coverage=coverage,
        total_days=total_days,
        start_date=start_date,
        lead_id=lead_id,
        author_id=author_id,
        business_days=business_days,
    )
    users_by_id = {u.pk: u for u in User.objects.filter(pk__in=user_ids)}
    rows = [
        {
            "user": users_by_id.get(r["user_id"]),
            "user_id": r["user_id"],
            "role": r["role"],
            "start": r["start"],
            "days": r["days"],
            "end": r["end"],
        }
        for r in plan
        if r["user_id"] in users_by_id
    ]

    data = {
        "html_form": loader.render_to_string(
            "partials/scheduler/scheduling_assistant_plan.html",
            {
                "job": job,
                "phase": phase,
                "rows": rows,
                "coverage": coverage,
                "total_days": total_days,
                "lead_id": lead_id or (rows[0]["user_id"] if rows else None),
                "author_id": author_id,
            },
            request=request,
        )
    }
    return JsonResponse(data)
