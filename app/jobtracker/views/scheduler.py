import re

from django.shortcuts import get_object_or_404, redirect
from django.core.exceptions import PermissionDenied, SuspiciousOperation, ValidationError
from django.http import JsonResponse, HttpResponse, HttpResponseBadRequest, QueryDict
from django.template import loader
from django.db import transaction
from django.db.models import Q, Prefetch
from django.views.generic.edit import DeleteView
from django.urls import reverse_lazy, reverse
from django.views.decorators.http import require_POST
from chaotica_utils.views import page_defaults
from chaotica_utils.views import ChaoticaBaseView
from chaotica_utils.views import log_system_activity
from chaotica_utils.models import User
from guardian.shortcuts import get_objects_for_user
from ..models import (
    Job,
    TimeSlot,
    UserSkill,
    Phase,
    OrganisationalUnitMember,
    Project,
    OrganisationalUnitRole,
    TimeSlotComment,
)
from ..decorators import unit_permission_required_or_403, job_permission_required_or_403
from ..forms import (
    NonDeliveryTimeSlotModalForm,
    SchedulerFilter,
    ChangeTimeSlotDateModalForm,
    DeliveryTimeSlotModalForm,
    ProjectTimeSlotModalForm,
    CommentTimeSlotModalForm,
    ChangeTimeSlotCommentDateModalForm,
    MoveScheduleSlotsForm,
    ScheduleShiftForm,
    ScheduleSwapForm,
    ScheduleOnsiteForm,
)
from ..enums import UserSkillRatings, TimeSlotDeliveryRole, PhaseStatuses, DefaultTimeSlotTypes, JobStatuses
from ..models import ScheduleAction, ScheduleActionType
from ..models.timeslot import RM_MANAGED_MESSAGE
from ..utils import (
    assigned_role_map,
    job_assigned_role_map,
    phase_assigned_role_map,
    can_view_job_schedule,
    label_slots_for,
    SlotDetailVisibility,
    viewable_schedule_user_pks,
    user_has_unit_perms,
)
from .. import schedule_history, schedule_tidy
from django.template.defaultfilters import pluralize
import logging
from django.contrib.auth.decorators import login_required
from chaotica_utils.utils import (
    clean_int,
    clean_date,
    clean_datetime,
    clean_fullcalendar_datetime,
    datetime_startofday,
    datetime_endofday,
)
from chaotica_utils.models import Holiday
from django.contrib import messages
from django.utils.html import escape
import time
from constance import config


logger = logging.getLogger(__name__)


def _slot_units(slot):
    """Resolve the org unit(s) that govern scheduling permission for a slot.

    Delivery slots → the job's unit; project slots → the project's unit; comment
    and internal / leave slots (which have neither phase nor project) → the units
    the slot's *user* belongs to. Returns a list (possibly empty)."""
    if getattr(slot, "phase", None):
        return [slot.phase.job.unit] if slot.phase.job.unit else []
    if getattr(slot, "project", None):
        unit = getattr(slot.project, "unit", None)
        return [unit] if unit else []
    # Comment / internal slot — governed by the slot user's current units.
    user = getattr(slot, "user", None)
    if user is not None:
        return [
            m.unit
            for m in user.unit_memberships.filter(left_date__isnull=True).select_related("unit")
        ]
    return []


def _verify_slot_unit_access(request, slot):
    """Verify the requesting user may schedule the slot's governing unit(s).

    Covers TimeSlot (phase / project / internal) and TimeSlotComment (user-only).
    Raises PermissionDenied when the slot is governed by unit(s) the user cannot
    schedule. Mirrors the per-resource check in ``clear_scheduler_range``."""
    if not _can_schedule_slot(request.user, slot):
        raise PermissionDenied


def _can_schedule_slot(user, slot):
    """Whether ``user`` may schedule the unit(s) governing ``slot``.

    Nothing governing it (a project with no unit, or someone in no unit) needs
    a global scheduler. A comment must also be one the user may see: another
    silo's comment is hidden from them (D15), so it can't be read, moved or
    deleted by its pk either."""
    units = _slot_units(slot)
    if not units:
        allowed = user.has_perm("jobtracker.can_schedule_job")
    else:
        allowed = any(user.has_perm("jobtracker.can_schedule_job", u) for u in units)
    if allowed and isinstance(slot, TimeSlotComment):
        from ..silo import SiloViewer

        allowed = SiloViewer(user).comment_ok(slot)
    return allowed


def _verify_unit_schedulable(request, unit):
    """Raise PermissionDenied unless the user can schedule the given unit.

    Used by the job/project create paths: the ``@unit_permission_required_or_403``
    decorator only proves the caller can schedule *some* unit, so the target
    job/project unit taken from request params must be re-verified here."""
    if unit and not request.user.has_perm("jobtracker.can_schedule_job", unit):
        raise PermissionDenied


def _verify_users_schedulable(request, users):
    """Raise PermissionDenied unless the user can schedule every target user's
    unit(s). For user-owned slots (internal / leave / comment) that aren't tied
    to a job or project, and for clearing someone's range.

    Someone in no unit has nobody to schedule them but a global scheduler
    (holding ``can_schedule_job`` site-wide) - not anyone who can schedule
    some unit."""
    for resource in users:
        units = [m.unit for m in resource.unit_memberships.select_related("unit").all()]
        if not units:
            if not request.user.has_perm("jobtracker.can_schedule_job"):
                raise PermissionDenied
        elif not any(request.user.has_perm("jobtracker.can_schedule_job", u) for u in units):
            raise PermissionDenied


def comment_scheduling_unit(author, person):
    """The unit whose scheduling rights ``author`` writes a comment on
    ``person``'s schedule under (D15): the first of the person's current
    units the author can schedule. ``None`` if none (e.g. a global
    scheduler commenting on someone in no unit)."""
    for membership in (
        person.unit_memberships.filter(left_date__isnull=True)
        .select_related("unit")
        .order_by("unit__name")
    ):
        if author.has_perm("jobtracker.can_schedule_job", membership.unit):
            return membership.unit
    return None


def _check_framework_slot(framework, updated_slot, old_slot, request, force=False, overrides=None):
    """Check framework constraints (closed, over-allocation) for a modified slot.
    Returns a data dict if blocked, or None if OK. A bypassed (forced) warning
    is appended to ``overrides`` so the save can record what was overridden."""
    if framework.closed:
        return {
            "form_is_valid": False,
            "logic_checks_failed": True,
            "logic_checks_can_bypass": False,
            "logic_checks_feedback": loader.render_to_string(
                "partials/scheduler/logicchecks/framework_closed.html",
                {"framework": framework},
                request=request,
            ),
        }
    hours_in_day = framework.get_hours_in_day()
    old_days = round(old_slot.get_business_hours() / hours_in_day, 1) if hours_in_day else 0
    new_days = round(updated_slot.get_business_hours() / hours_in_day, 1) if hours_in_day else 0
    days_allocated = framework.days_allocated()
    new_total = days_allocated - old_days + new_days
    if new_total > framework.total_days:
        if not framework.allow_over_allocation:
            return {
                "form_is_valid": False,
                "logic_checks_failed": True,
                "logic_checks_can_bypass": False,
                "logic_checks_feedback": loader.render_to_string(
                    "partials/scheduler/logicchecks/framework_over_allocated.html",
                    {
                        "framework": framework,
                        "days_allocated": days_allocated - old_days,
                        "slot_days": new_days,
                        "new_total": new_total,
                    },
                    request=request,
                ),
            }
        elif force:
            _note_override(overrides, "over framework budget")
        else:
            return {
                "form_is_valid": False,
                "logic_checks_failed": True,
                "logic_checks_can_bypass": True,
                "logic_checks_feedback": loader.render_to_string(
                    "partials/scheduler/logicchecks/framework_over_budget_warning.html",
                    {
                        "framework": framework,
                        "days_allocated": days_allocated - old_days,
                        "slot_days": new_days,
                        "new_total": new_total,
                    },
                    request=request,
                ),
            }
    return None


def _note_override(overrides, label):
    """Collect a bypassed warning's label (for the forced ScheduleAction)."""
    if overrides is not None and label not in overrides:
        overrides.append(label)


def _overlap_label(slots):
    n = len(slots) if isinstance(slots, (list, tuple, set)) else slots.count()
    return "overlap with {} booking{}".format(n, "" if n == 1 else "s")


def _check_phase_scoped(slot, request, force=False, old_slot=None, overrides=None):
    """Check if scheduling this slot would exceed the phase's scoped hours
    for the slot's delivery role. Returns a data dict if warning needed, or None if OK.
    This is a bypassable warning — schedulers can force-save."""
    phase = slot.phase
    if not phase or not slot.deliveryRole:
        return None

    scoped_hours = phase.get_total_scoped_by_type(slot.deliveryRole)
    if scoped_hours <= 0:
        return None  # No scope set — nothing to warn about

    scheduled_hours = float(phase.get_total_scheduled_by_type(slot.deliveryRole))
    slot_hours = float(slot.get_business_hours())
    scoped_hours = float(scoped_hours)

    # For edits, subtract the old slot's hours to avoid double-counting
    if old_slot and old_slot.pk and old_slot.deliveryRole == slot.deliveryRole:
        scheduled_hours -= float(old_slot.get_business_hours())

    new_total_hours = scheduled_hours + slot_hours
    if new_total_hours <= scoped_hours:
        return None  # Within scope

    if force:
        _note_override(overrides, "over scope")
        return None  # User chose to bypass

    hours_in_day = float(phase.get_hours_in_day()) if phase.get_hours_in_day() else 0
    delivery_role_name = dict(TimeSlotDeliveryRole.CHOICES).get(
        slot.deliveryRole, "Unknown"
    )

    return {
        "form_is_valid": False,
        "logic_checks_failed": True,
        "logic_checks_can_bypass": True,
        "logic_checks_feedback": loader.render_to_string(
            "partials/scheduler/logicchecks/phase_over_scoped.html",
            {
                "phase": phase,
                "delivery_role_name": delivery_role_name,
                "scoped_hours": round(scoped_hours, 1),
                "scoped_days": round(scoped_hours / hours_in_day, 1) if hours_in_day else 0,
                "scheduled_hours": round(scheduled_hours, 1),
                "scheduled_days": round(scheduled_hours / hours_in_day, 1) if hours_in_day else 0,
                "slot_hours": round(slot_hours, 1),
                "slot_days": round(slot_hours / hours_in_day, 1) if hours_in_day else 0,
                "new_total_hours": round(new_total_hours, 1),
                "new_total_days": round(new_total_hours / hours_in_day, 1) if hours_in_day else 0,
            },
            request=request,
        ),
    }


def _check_onboarding(slot, request, force=False, overrides=None):
    """Enforce client onboarding for a delivery slot's assigned user.

    Returns a logic-check data dict (or None), mirroring the return shape of
    _check_phase_scoped so it drops into any slot create/change path.
    Non-bypassable if the user has no onboarding record for the client;
    a bypassable "stale" warning if their onboarding has lapsed."""
    if not slot.is_delivery() or not slot.phase:
        return None
    client = slot.phase.job.client
    if not client.onboarding_required:
        return None

    onboarding = client.onboarded_users.filter(user=slot.user).first()
    if onboarding is None:
        return {
            "form_is_valid": False,
            "logic_checks_failed": True,
            "logic_checks_can_bypass": False,
            "logic_checks_feedback": loader.render_to_string(
                "partials/scheduler/logicchecks/not_onboarded.html",
                {"slot": slot, "phase": slot.phase},
                request=request,
            ),
        }

    if onboarding.is_stale and force:
        _note_override(overrides, "stale onboarding")
    elif onboarding.is_stale:
        return {
            "form_is_valid": False,
            "logic_checks_failed": True,
            "logic_checks_can_bypass": True,
            "logic_checks_feedback": loader.render_to_string(
                "partials/scheduler/logicchecks/stale_onboarding.html",
                {"slot": slot, "phase": slot.phase},
                request=request,
            ),
        }
    return None


@login_required
def view_scheduler(request):
    saved = request.user.scheduler_default_filter
    # No explicit query + a saved default + not explicitly opting out -> apply default.
    # Any query string (bookmark, ?nofilter=1, or the ?_dv=1 we redirect to) skips this,
    # so there is no redirect loop.
    if not request.GET and saved:
        return redirect(f"{reverse('view_scheduler')}?{saved}&_dv=1")
    context = {"scheduler_scope": "global"}
    template = loader.get_template("scheduler.html")
    context = {**context, **page_defaults(request)}
    context["filter_form"] = SchedulerFilter(request.GET, user=request.user, offer_clients=True)
    context["has_default_filter"] = bool(saved)
    context["is_default_view"] = request.GET.get("_dv") == "1"
    # Same test the edit endpoints apply: no scheduling rights anywhere ->
    # read-only timeline instead of edit tools that 403.
    context["sched_readonly"] = not user_has_unit_perms(
        request.user, "jobtracker.can_schedule_job"
    )
    return HttpResponse(template.render(context, request))


def _describe_scheduler_filter(form):
    """Human-readable summary of the applied SchedulerFilter, for the export cover."""
    if not form.is_valid():
        return "None"
    parts = []
    for name, field in form.fields.items():
        value = form.cleaned_data.get(name)
        if not value or name == "compressed_view":
            continue
        if isinstance(value, bool):
            text = "Yes"
        elif hasattr(value, "__iter__") and not isinstance(value, str):
            text = ", ".join(str(v) for v in value)
        elif getattr(field, "choices", None) and not hasattr(field, "queryset"):
            text = str(dict(field.choices).get(value, value))
        else:
            text = str(value)
        if text:
            parts.append("{}: {}".format(field.label or name, text))
    return "\n".join(parts) or "None"


@login_required
def export_scheduler_view(request):
    """XLSX of the global scheduler as currently shown: the page's SchedulerFilter
    applied exactly as the members/slots feeds apply it, across the date range the
    page has loaded (``start``/``end``, sent by the toolbar Export button)."""
    from django.utils import timezone
    from ..schedule_export import build_scheduler_xlsx, SCHEDULER_EXPORT_MAX_DAYS
    from ..utils import (
        _filter_users_on_query,
        collect_schedule_slots,
        SchedulerFocus,
        scheduler_member_rows,
    )

    try:
        start = clean_fullcalendar_datetime(request.GET.get("start"))
        end = clean_fullcalendar_datetime(request.GET.get("end"))
    except (ValueError, SuspiciousOperation):
        start = end = None
    if not start or not end or end < start:
        return HttpResponseBadRequest("A valid start and end are required.")
    start_date = timezone.localtime(start).date()
    end_date = timezone.localtime(end).date()
    if (end_date - start_date).days + 1 > SCHEDULER_EXPORT_MAX_DAYS:
        return HttpResponseBadRequest(
            "Export range is limited to {} days — zoom in and try again.".format(
                SCHEDULER_EXPORT_MAX_DAYS
            )
        )

    filter_form = SchedulerFilter(request.GET, user=request.user)
    cleaned_data = filter_form.cleaned_data if filter_form.is_valid() else None

    # Drop the blanket ``timeslots`` prefetch _filter_users_on_query adds — it
    # would load every slot each user has ever had; the window is fetched below.
    filtered_users = (
        _filter_users_on_query(request, cleaned_data)
        .prefetch_related(None)
        .prefetch_related(
            "unit_memberships",
            "unit_memberships__unit",
            "job_level_history",
            "job_level_history__job_level",
        )
    )
    # The users filter is lenient (stale / inactive pks are dropped so a saved
    # view survives). For an export that would silently widen "these people"
    # to EVERYONE when none resolve - export nobody instead.
    requested_users = [v for v in request.GET.getlist("users") if v]
    if requested_users and not (cleaned_data or {}).get("users"):
        filtered_users = filtered_users.none()
    members = scheduler_member_rows(
        request, filtered_users=filtered_users, start=start, end=end, include_html=False
    )
    users = {u.pk: u for u in filtered_users}
    members = [m for m in members if m["id"] in users]
    dataset = collect_schedule_slots(filtered_users, start, end)

    focus = SchedulerFocus(cleaned_data)
    hide_unfocused = focus.active and request.GET.get("hide_unfocused") == "1"

    fmt = "%d %b %Y"
    header_rows = [
        ("Date Range", "{} to {}".format(start_date.strftime(fmt), end_date.strftime(fmt))),
        ("Filters", _describe_scheduler_filter(filter_form)),
        ("Resources", str(len(members))),
        ("Other Slots", (
            "HIDDEN — only work matching the filters is shown; days booked on "
            "hidden work are marked Unavailable" if hide_unfocused
            else "Shown greyed" if focus.active else "n/a (no job/phase/client/project/service category filter)"
        )),
        ("Generated", "{} by {}".format(
            timezone.localtime().strftime("%d %b %Y %H:%M"), request.user.get_full_name()
        )),
    ]
    return build_scheduler_xlsx(
        members,
        users,
        dataset,
        start_date,
        end_date,
        filename="schedule-{}-to-{}".format(start_date.isoformat(), end_date.isoformat()),
        title="Schedule — {} to {}".format(start_date.strftime(fmt), end_date.strftime(fmt)),
        header_rows=header_rows,
        focus=focus,
        hide_unfocused=hide_unfocused,
        visibility=SlotDetailVisibility(request.user),
    )


# Cap the stored filter to bound the redirect Location header / row size.
_MAX_DEFAULT_FILTER_LEN = 4000


@login_required
@require_POST
def set_scheduler_filter_default(request):
    """Persist the current scheduler filter as the user's default view.

    The raw POST is never stored: it is parsed through ``SchedulerFilter`` and
    re-serialised from only the form's declared fields with ``QueryDict.urlencode()``.
    This whitelists known fields and percent-encodes the result, so unknown/injected
    keys (``_dv``, ``nofilter``, CRLF/``#`` tricks) can never enter the stored value or
    the later auto-load redirect.
    """
    raw = request.POST.get("filter", "")[:_MAX_DEFAULT_FILTER_LEN]
    submitted = QueryDict(raw)
    form = SchedulerFilter(submitted, user=request.user)
    form.is_valid()
    clean = QueryDict(mutable=True)
    for name in form.fields:
        vals = submitted.getlist(name)
        if any(v for v in vals):
            clean.setlist(name, vals)
    request.user.scheduler_default_filter = clean.urlencode()
    request.user.save(update_fields=["scheduler_default_filter"])
    return JsonResponse({"ok": True})


@login_required
@require_POST
def clear_scheduler_filter_default(request):
    """Remove the user's saved default scheduler view."""
    request.user.scheduler_default_filter = ""
    request.user.save(update_fields=["scheduler_default_filter"])
    return JsonResponse({"ok": True})


def _scope_history_qs(request, source):
    """Filter the ScheduleAction log to the requested scope and authorise it.

    Returns ``(queryset, viewable_user_pks)``:
    - phase/job param → that scope, but only after ``view_job_schedule`` is
      confirmed on the job (returns an empty queryset otherwise, so a caller can
      never read a job/phase they may not see). ``viewable_user_pks`` is ``None``
      (whole scope already authorised).
    - neither → recent global activity; ``viewable_user_pks`` is the set of users
      whose slots the requester may see, so the delta layer can filter payloads."""
    job_id = clean_int(source.get("job"))
    phase_id = clean_int(source.get("phase"))
    qs = ScheduleAction.objects.select_related("actor").order_by("-created")
    if phase_id:
        phase = Phase.objects.select_related("job__unit").filter(pk=phase_id).first()
        if not phase or not can_view_job_schedule(request.user, phase.job, phase):
            return qs.none(), None
        return qs.filter(phase_id=phase_id), None
    if job_id:
        job = Job.objects.select_related("unit").filter(pk=job_id).first()
        if not job or not can_view_job_schedule(request.user, job):
            return qs.none(), None
        return qs.filter(job_id=job_id), None
    return qs, viewable_schedule_user_pks(request.user)


@login_required
def schedule_action_revert(request):
    """Revert a single ScheduleAction (pk in POST body)."""
    if request.method != "POST":
        return HttpResponseBadRequest()
    pk = clean_int(request.POST.get("pk"))
    action = get_object_or_404(ScheduleAction, pk=pk)
    try:
        inverse = schedule_history.revert(action, request.user)
    except PermissionDenied:
        return JsonResponse(
            {"ok": False, "error": "You don't have permission to revert this change."},
            status=403,
        )
    except ValidationError as e:
        return JsonResponse({"ok": False, "error": " ".join(e.messages)})
    return JsonResponse({"ok": True, "action_id": inverse.pk if inverse else None})


@login_required
def schedule_action_undo(request):
    """Ctrl+Z: revert the requesting user's most-recent non-reverted own change in
    this scope. REVERT actions are excluded so undo walks back through real edits
    (redo is available from the history panel)."""
    if request.method != "POST":
        return HttpResponseBadRequest()
    qs, _viewable = _scope_history_qs(request, request.POST)
    qs = qs.filter(actor=request.user, reverted=False).exclude(
        action_type=ScheduleActionType.REVERT
    )
    action = qs.first()
    if not action:
        return JsonResponse({"ok": False, "error": "Nothing to undo."})
    try:
        inverse = schedule_history.revert(action, request.user)
    except PermissionDenied:
        return JsonResponse(
            {"ok": False, "error": "You can no longer schedule this work, so it can't be undone."},
            status=403,
        )
    except ValidationError as e:
        return JsonResponse({"ok": False, "error": " ".join(e.messages)})
    return JsonResponse(
        {"ok": True, "reverted": action.pk, "action_id": inverse.pk if inverse else None}
    )


@login_required
def view_own_schedule_timeslots(request):
    # Change FullCalendar format to DateTime
    start = clean_fullcalendar_datetime(request.GET.get("start", None))
    end = clean_fullcalendar_datetime(request.GET.get("end", None))
    data = request.user.get_timeslots(
        start=start,
        end=end,
    )
    return JsonResponse(data, safe=False)


@login_required
def view_own_schedule_holidays(request):
    # Change FullCalendar format to DateTime
    start = clean_fullcalendar_datetime(request.GET.get("start", None))
    end = clean_fullcalendar_datetime(request.GET.get("end", None))
    data = request.user.get_holidays(
        start=start,
        end=end,
    )
    return JsonResponse(data, safe=False)


@unit_permission_required_or_403("jobtracker.can_schedule_job")
def change_scheduler_slot_comment_date(request, pk=None):
    """Changes the date of the specified timeslotcomment. Used when we don't care what the type is.

    Args:
        request (Django request): Django request
        pk (int, optional): PK of the TimeSlot. Not actually optional but made options so we can append the PK in JS client-side.

    Returns:
        _type_: JSONResponse
    """
    if not pk:
        # We only do this because we want to generate the URL in JS land
        return HttpResponseBadRequest()
    slot = get_object_or_404(TimeSlotComment, pk=pk)
    _verify_slot_unit_access(request, slot)
    data = dict()
    if request.method == "POST":
        before = schedule_history.snapshot_comment(slot)
        form = ChangeTimeSlotCommentDateModalForm(request.POST, instance=slot)
        if form.is_valid():
            comment = form.save()
            schedule_history.record(
                request.user, ScheduleActionType.UPDATE,
                [before], [schedule_history.snapshot_comment(comment)],
            )
            data["form_is_valid"] = True
        else:
            data["form_is_valid"] = False
            data["form_errors"] = form.errors
    else:
        # Send the modal
        form = ChangeTimeSlotCommentDateModalForm(instance=slot)

    context = {"form": form}
    data["html_form"] = loader.render_to_string(
        "jobtracker/modals/job_slot.html", context, request=request
    )
    return JsonResponse(data)


@unit_permission_required_or_403("jobtracker.can_schedule_job")
def change_scheduler_slot_comment(request, pk=None):
    """Changes a TimeSlot entry. Returns different forms based on the type of TimeSlot

    Args:
        request (_type_): _description_
        pk (_type_, optional): PK of the TimeSlot. Optional to allow clientside construction

    Returns:
        JsonResponse: _description_
    """
    if not pk:
        # We only do this because we want to generate the URL in JS land
        return HttpResponseBadRequest()
    slot = get_object_or_404(TimeSlotComment, pk=pk)
    _verify_slot_unit_access(request, slot)
    data = dict()
    if request.method == "POST":
        before = schedule_history.snapshot_comment(slot)
        form = CommentTimeSlotModalForm(request.POST, instance=slot)

        if form.is_valid():
            comment = form.save()
            schedule_history.record(
                request.user, ScheduleActionType.UPDATE,
                [before], [schedule_history.snapshot_comment(comment)],
            )
            data["form_is_valid"] = True
        else:
            data["form_is_valid"] = False
            data["form_errors"] = form.errors
    else:
        # Send the modal
        form = CommentTimeSlotModalForm(instance=slot)

    context = {"form": form}
    data["html_form"] = loader.render_to_string(
        "jobtracker/modals/job_slot_comment.html", context, request=request
    )
    return JsonResponse(data)


@unit_permission_required_or_403("jobtracker.can_schedule_job")
def change_scheduler_slot_date(request, pk=None):
    """Changes the date of the specified timeslot. Used when we don't care what the type is.

    Args:
        request (Django request): Django request
        pk (int, optional): PK of the TimeSlot. Not actually optional but made options so we can append the PK in JS client-side.

    Returns:
        _type_: JSONResponse
    """
    if not pk:
        # We only do this because we want to generate the URL in JS land
        return HttpResponseBadRequest()
    slot = get_object_or_404(TimeSlot, pk=pk)
    _verify_slot_unit_access(request, slot)
    # Annual leave is owned by its leave request, not the scheduler — refuse to
    # move or edit it here (other non-working types e.g. Sick are fine to edit).
    if slot.rm_managed:
        return JsonResponse({"form_is_valid": False, "error": RM_MANAGED_MESSAGE})
    if slot.is_leave():
        return JsonResponse({
            "form_is_valid": False,
            "error": "Annual leave can't be moved from the scheduler — manage it via the leave request.",
        })
    data = dict()
    if request.method == "POST":
        before = schedule_history.snapshot(slot)
        force = schedule_history.is_forced(request.POST.get("force"))
        # The form mutates ``slot`` in place, so keep the stored version (for
        # the scope / framework deltas) and what it already overlapped (so an
        # edit only warns about NEW overlaps, not ones it already had).
        before_slot = TimeSlot.objects.get(pk=slot.pk)
        old_overlap_pks = set(slot.overlapping_slots().values_list("pk", flat=True))
        form = ChangeTimeSlotDateModalForm(request.POST, instance=slot)
        if form.is_valid():
            updated_slot = form.save(commit=False)
            # Re-verify against the edited values (e.g. a new user).
            _verify_slot_unit_access(request, updated_slot)
            # Booking guard first: no point asking framework/scope questions
            # about a slot that can't move at all.
            error = _booking_rule_error(updated_slot)
            if error:
                return JsonResponse({"form_is_valid": False, "error": error})
            overrides = []
            _data = _edit_logic_checks(
                request, updated_slot, before_slot, old_overlap_pks, force, overrides
            )
            if _data:
                _data["html_form"] = loader.render_to_string(
                    "jobtracker/modals/job_slot.html", {"form": form}, request=request
                )
                return JsonResponse(_data)
            try:
                updated_slot.save()
            except ValidationError as e:
                # Booking guard (e.g. phase delivered / job completed): tell the
                # timeline why so it can revert the drag with a clear message.
                return JsonResponse({"form_is_valid": False, "error": " ".join(e.messages)})
            schedule_history.record(
                request.user, ScheduleActionType.UPDATE,
                [before], [schedule_history.snapshot(updated_slot)],
                forced=bool(overrides),
                overridden="; ".join(overrides),
                override_reason=_override_reason(request),
            )
            data["form_is_valid"] = True
        else:
            data["form_is_valid"] = False
            data["form_errors"] = form.errors
            # Surface a plain-text reason so drag/resize (which can't render the
            # modal form) can tell the user *why* the change was rejected.
            reasons = []
            for field, errors in form.errors.items():
                label = "" if field == "__all__" else f"{field}: "
                reasons.extend(f"{label}{err}" for err in errors)
            if reasons:
                data["error"] = " ".join(reasons)
    else:
        # Send the modal
        form = ChangeTimeSlotDateModalForm(instance=slot)

    context = {"form": form}
    data["html_form"] = loader.render_to_string(
        "jobtracker/modals/job_slot.html", context, request=request
    )
    return JsonResponse(data)


@unit_permission_required_or_403("jobtracker.can_schedule_job")
def change_scheduler_slot(request, pk=None):
    """Changes a TimeSlot entry. Returns different forms based on the type of TimeSlot

    Args:
        request (_type_): _description_
        pk (_type_, optional): PK of the TimeSlot. Optional to allow clientside construction

    Returns:
        JsonResponse: _description_
    """
    if not pk:
        # We only do this because we want to generate the URL in JS land
        return HttpResponseBadRequest()
    slot = get_object_or_404(TimeSlot, pk=pk)
    _verify_slot_unit_access(request, slot)
    # Annual leave is owned by its leave request, not the scheduler — refuse to
    # move or edit it here (other non-working types e.g. Sick are fine to edit).
    if slot.rm_managed:
        return JsonResponse({"form_is_valid": False, "error": RM_MANAGED_MESSAGE})
    if slot.is_leave():
        return JsonResponse({
            "form_is_valid": False,
            "error": "Annual leave can't be moved from the scheduler — manage it via the leave request.",
        })
    data = dict()

    if request.method == "POST":
        before = schedule_history.snapshot(slot)
        force = schedule_history.is_forced(request.POST.get("force"))
        # The form mutates ``slot`` in place, so keep the stored version (for
        # the scope / framework deltas) and what it already overlapped (so an
        # edit only warns about NEW overlaps, not ones it already had).
        before_slot = TimeSlot.objects.get(pk=slot.pk)
        old_overlap_pks = set(slot.overlapping_slots().values_list("pk", flat=True))
        if slot.is_delivery():
            form = DeliveryTimeSlotModalForm(request.POST, instance=slot)
        elif slot.is_project():
            form = ProjectTimeSlotModalForm(request.POST, instance=slot)
        else:
            form = NonDeliveryTimeSlotModalForm(request.POST, instance=slot)

        if form.is_valid():
            updated_slot = form.save(commit=False)
            # Re-verify against the edited values (new phase / project / user).
            _verify_slot_unit_access(request, updated_slot)
            error = _booking_rule_error(updated_slot)
            if error:
                form.add_error(None, error)
                data["form_is_valid"] = False
                data["error"] = error
                data["html_form"] = loader.render_to_string(
                    "jobtracker/modals/job_slot.html", {"form": form}, request=request
                )
                return JsonResponse(data)
            overrides = []
            _data = _edit_logic_checks(
                request, updated_slot, before_slot, old_overlap_pks, force, overrides
            )
            if _data:
                _data["html_form"] = loader.render_to_string(
                    "jobtracker/modals/job_slot.html", {"form": form}, request=request
                )
                return JsonResponse(_data)
            try:
                updated_slot.save()
            except ValidationError as e:
                return JsonResponse({"form_is_valid": False, "error": " ".join(e.messages)})
            schedule_history.record(
                request.user, ScheduleActionType.UPDATE,
                [before], [schedule_history.snapshot(updated_slot)],
                forced=bool(overrides),
                overridden="; ".join(overrides),
                override_reason=_override_reason(request),
            )
            data["form_is_valid"] = True
        else:
            data["form_is_valid"] = False
            data["form_errors"] = form.errors
    else:
        # Send the modal
        if slot.is_delivery():
            form = DeliveryTimeSlotModalForm(instance=slot)
        elif slot.is_project():
            form = ProjectTimeSlotModalForm(instance=slot)
        else:
            form = NonDeliveryTimeSlotModalForm(instance=slot)

    context = {"form": form}
    data["html_form"] = loader.render_to_string(
        "jobtracker/modals/job_slot.html", context, request=request
    )
    return JsonResponse(data)


########
## Timeslot Creation Methods


def _selected_users(request):
    """Resolve target users for a create/clear action. Supports batch via a
    `users` CSV param; falls back to a single `resource_id`. Order preserved."""
    raw = request.GET.get("batch_users") or request.POST.get("batch_users") or ""
    ids = [int(x) for x in raw.split(",") if x.strip().isdigit()]
    if not ids:
        rid = clean_int(request.GET.get("resource_id") or request.POST.get("resource_id"))
        if rid:
            ids = [rid]
    by_pk = {u.pk: u for u in User.objects.filter(pk__in=ids)}
    return [by_pk[i] for i in ids if i in by_pk]


def _edit_logic_checks(request, updated_slot, old_slot, old_overlap_pks, force, overrides):
    """Bypassable / blocking checks for an edited or dragged slot - the same
    rules as create. Returns a logic-check data dict, or None to save. Forced
    bypasses are appended to ``overrides``."""
    if updated_slot.is_delivery() and updated_slot.phase:
        framework = updated_slot.phase.job.associated_framework
        if framework:
            _data = _check_framework_slot(
                framework, updated_slot, old_slot, request, force=force, overrides=overrides
            )
            if _data:
                return _data
        _data = _check_phase_scoped(
            updated_slot, request, force=force, old_slot=old_slot, overrides=overrides
        )
        if _data:
            return _data
        # Non-bypassable if reassigning to a not-onboarded user (BUG-004)
        _data = _check_onboarding(updated_slot, request, force=force, overrides=overrides)
        if _data:
            return _data
    if updated_slot.is_delivery() or updated_slot.is_project():
        moved = (
            old_slot.start != updated_slot.start
            or old_slot.end != updated_slot.end
            or old_slot.user_id != updated_slot.user_id
        )
        if moved:
            overlaps = updated_slot.overlapping_slots()
            if old_slot.user_id == updated_slot.user_id:
                overlaps = overlaps.exclude(pk__in=old_overlap_pks)
            return _check_overlaps(updated_slot, overlaps, request, force, overrides)
    return None


def _booking_rule_error(slot):
    """User-facing booking rule for an edited delivery slot, or ``None``.

    New slots, and slots moved onto another phase, must be on a bookable
    phase (Phase.booking_block_reason); moving / resizing an existing slot on
    its own phase only needs the phase to be reschedulable (a Draft phase's
    pencilled-in slots can be tidied up). Moving a slot *off* a locked phase is
    refused too. Compares against the stored row because
    ``form.save(commit=False)`` mutates the instance in place.
    """
    if not (slot.is_delivery() and slot.phase_id):
        return None
    old = None
    if slot.pk:
        old = TimeSlot.objects.filter(pk=slot.pk).select_related("phase", "phase__job").first()
    if old is not None:
        changed = (
            old.phase_id != slot.phase_id
            or old.start != slot.start
            or old.end != slot.end
            or old.user_id != slot.user_id
        )
        if not changed:
            return None
        if old.phase_id and old.phase_id != slot.phase_id:
            reason = old.phase.booking_block_reason(existing=True)
            if reason:
                return "{} can't be rescheduled. {}".format(old.phase, reason)
    same_phase = old is not None and old.phase_id == slot.phase_id
    reason = slot.phase.booking_block_reason(existing=same_phase)
    if reason:
        return "{} can't be scheduled. {}".format(slot.phase, reason)
    return None


_CONFIRM_PROMPT_RE = re.compile(r"<p[^>]*>[^<]*confirm you wish[^<]*</p>", re.IGNORECASE)


def no_bypass_feedback(feedback):
    """Logic-check feedback for a caller that never offers the bypass (the
    scheduling assistant): drops the "Confirm you wish to proceed…" prompts,
    which only make sense alongside a confirm button."""
    return _CONFIRM_PROMPT_RE.sub("", feedback or "").strip()


def _evaluate_delivery_slot(slot, request, force, check_overlaps=True):
    """Run all delivery-slot logic checks for ONE unsaved slot (no save).
    Mirrors the inline checks in create_scheduler_phase_slot.
    Set check_overlaps=False to skip the overlap branch (the single-user create
    path handles overlaps via the around/over/destructive chooser instead).
    Returns {"failed": bool, "can_bypass": bool, "feedback": str}."""
    result = {"failed": False, "can_bypass": True, "feedback": ""}

    # Non-bypassable: phase/job not bookable (TimeSlot.save() enforces this too)
    reason = slot.phase.booking_block_reason()
    if reason:
        return {"failed": True, "can_bypass": False,
                "feedback": loader.render_to_string(
                    "partials/scheduler/logicchecks/phase_closed.html",
                    {"phase": slot.phase, "reason": reason},
                    request=request)}

    slots = slot.overlapping_slots()
    framework = slot.phase.job.associated_framework

    # Non-bypassable: framework closed
    if framework and framework.closed:
        return {"failed": True, "can_bypass": False,
                "feedback": loader.render_to_string(
                    "partials/scheduler/logicchecks/framework_closed.html",
                    {"framework": framework}, request=request)}

    # Non-bypassable: framework over-allocation
    if framework and not framework.allow_over_allocation:
        slot_hours = slot.get_business_hours()
        hours_in_day = framework.get_hours_in_day()
        slot_days = round(slot_hours / hours_in_day, 1) if hours_in_day else 0
        days_allocated = framework.days_allocated()
        new_total = days_allocated + slot_days
        if new_total > framework.total_days:
            return {"failed": True, "can_bypass": False,
                    "feedback": loader.render_to_string(
                        "partials/scheduler/logicchecks/framework_over_allocated.html",
                        {"framework": framework, "days_allocated": days_allocated,
                         "slot_days": slot_days, "new_total": new_total}, request=request)}

    overrides = []
    result["overrides"] = overrides

    # Onboarding: non-bypassable if not onboarded, bypassable "stale" warning
    _onboard = _check_onboarding(slot, request, force=force, overrides=overrides)
    if _onboard:
        return {"failed": True, "can_bypass": _onboard["logic_checks_can_bypass"],
                "feedback": _onboard["logic_checks_feedback"], "overrides": overrides}

    # Bypassable checks: a warning unless forcing, in which case they're
    # noted in ``overrides`` so the save records what was overridden.
    _scoped = _check_phase_scoped(slot, request, force=force, overrides=overrides)
    if _scoped:
        result["failed"] = True
        result["can_bypass"] = True
        result["feedback"] += _scoped["logic_checks_feedback"]

    if framework and framework.allow_over_allocation:
        slot_hours = slot.get_business_hours()
        hours_in_day = framework.get_hours_in_day()
        slot_days = round(slot_hours / hours_in_day, 1) if hours_in_day else 0
        days_allocated = framework.days_allocated()
        new_total = days_allocated + slot_days
        if new_total > framework.total_days:
            if force:
                _note_override(overrides, "over framework budget")
            else:
                result["failed"] = True
                result["can_bypass"] = True
                result["feedback"] += loader.render_to_string(
                    "partials/scheduler/logicchecks/framework_over_budget_warning.html",
                    {"framework": framework, "days_allocated": days_allocated,
                     "slot_days": slot_days, "new_total": new_total}, request=request)

    if check_overlaps and slots:
        _merge_check(result, _check_overlaps(slot, slots, request, force, overrides))
    return result


def _merge_check(result, check):
    """Fold a logic-check data dict (or None) into an evaluate() result."""
    if not check:
        return
    result["failed"] = True
    if not check["logic_checks_can_bypass"]:
        result["can_bypass"] = False
    result["feedback"] += check["logic_checks_feedback"]


def _check_overlaps(slot, slots, request, force=False, overrides=None):
    """Overlap rule shared by create, edit and drag. ``slots`` are the bookings
    ``slot`` would overlap. Leave / unavailability always blocks - even on a
    forced resubmit; other bookings are a bypassable warning. Returns a
    logic-check data dict, or None if OK / forced."""
    if not slots:
        return None
    unavailable = slots.filter(slot_type__is_working=False)
    if unavailable.exists():
        return {
            "form_is_valid": False,
            "logic_checks_failed": True,
            "logic_checks_can_bypass": False,
            "logic_checks_feedback": loader.render_to_string(
                "partials/scheduler/logicchecks/unavailable.html",
                {"slot": slot, "unavailable_slots": label_slots_for(request.user, unavailable)},
                request=request),
        }
    if force:
        _note_override(overrides, _overlap_label(slots))
        return None
    return {
        "form_is_valid": False,
        "logic_checks_failed": True,
        "logic_checks_can_bypass": True,
        "logic_checks_feedback": loader.render_to_string(
            "partials/scheduler/logicchecks/overlaps.html",
            {"slot": slot, "overlapping_slots": label_slots_for(request.user, slots)},
            request=request),
    }


def _evaluate_project_slot(slot, request, force):
    """Overlap checks for ONE unsaved project slot (mirrors create_scheduler_project_slot)."""
    result = {"failed": False, "can_bypass": True, "feedback": "", "overrides": []}
    slots = slot.overlapping_slots()
    if slots:
        _merge_check(result, _check_overlaps(slot, slots, request, force, result["overrides"]))
    return result


def _run_batch_create(request, users, build_slot, evaluate, force):
    """Create one slot per user, running per-user `evaluate` checks.
    Returns the JsonResponse `data` dict. Single-user is the loop-of-one."""
    data = {"logic_checks_feedback": ""}
    batch = len(users) > 1
    evals = []
    for u in users:
        slot = build_slot(u)
        ev = evaluate(slot, request, force) if evaluate else {"failed": False, "can_bypass": True, "feedback": ""}
        evals.append((u, slot, ev))

    needs_confirm = [t for t in evals if t[2]["failed"] and t[2]["can_bypass"]]
    blocked = [t for t in evals if t[2]["failed"] and not t[2]["can_bypass"]]
    clean = [t for t in evals if not t[2]["failed"]]

    # First submit with outstanding bypassable warnings → ask to force.
    if needs_confirm and not force:
        data["form_is_valid"] = False
        data["logic_checks_failed"] = True
        data["logic_checks_can_bypass"] = True
        fb = ""
        if batch:
            fb += "<p>{} of {} selected people have warnings:</p>".format(
                len(needs_confirm), len(evals))
            if blocked:
                fb += "<p class='text-danger'>{} will be skipped (blocked): {}</p>".format(
                    len(blocked), escape(", ".join(str(u) for u, _, _ in blocked)))
        for u, _s, e in needs_confirm:
            if batch:
                fb += "<hr class='my-2'><strong>{}</strong>".format(escape(str(u)))
            fb += e["feedback"]
        data["logic_checks_feedback"] = fb
        return data

    # Save clean (+ forced bypassable); skip blocked. With force the bypassable
    # checks pass (and note what they overrode), so forced slots land in
    # ``clean``; leave / unavailability still blocks.
    to_save = clean + (needs_confirm if force else [])
    if not to_save and blocked:
        # Nothing bookable: say why instead of a silent "saved" with no slots.
        fb = ""
        for u, _s, e in blocked:
            if batch:
                fb += "<hr class='my-2'><strong>{}</strong>".format(escape(str(u)))
            fb += e["feedback"]
        data["form_is_valid"] = False
        data["logic_checks_failed"] = True
        data["logic_checks_can_bypass"] = False
        data["logic_checks_feedback"] = fb
        return data
    for _u, s, _e in to_save:
        s.save()
    data["_saved_slots"] = [s for _u, s, _e in to_save]
    overrides = []
    for _u, _s, e in to_save:
        for label in e.get("overrides", []):
            _note_override(overrides, label)
    data["_overrides"] = overrides
    data["form_is_valid"] = True
    if batch:
        summary = "Booked {} {}.".format(len(to_save), "person" if len(to_save) == 1 else "people")
        if blocked:
            summary += " Skipped {} (blocked): {}.".format(
                len(blocked), ", ".join(str(u) for u, _, _ in blocked))
        data["summary"] = summary
    return data


def _override_reason(request):
    return (request.POST.get("override_reason") or "").strip()[:2000]


def _record_created(request, data):
    """Log a CREATE ScheduleAction for slots saved by a create helper, popping the
    non-serialisable instance list out of the JSON response payload.

    ``_cleared`` (snapshots of slots a destructive booking deleted/split) goes in
    the same action so one undo restores them; ``_overrides`` marks it forced."""
    slots = data.pop("_saved_slots", None) or []
    cleared = data.pop("_cleared", None) or []
    overrides = data.pop("_overrides", None) or []
    if data.get("form_is_valid") and (slots or cleared):
        schedule_history.record(
            request.user,
            ScheduleActionType.BATCH if cleared else ScheduleActionType.CREATE,
            cleared,
            [
                schedule_history.snapshot_comment(s)
                if isinstance(s, TimeSlotComment)
                else schedule_history.snapshot(s)
                for s in slots
            ],
            forced=bool(overrides),
            overridden="; ".join(overrides),
            override_reason=_override_reason(request),
        )


def _occupied_dates(user, start, end, slot_type_pks=None):
    """Set of calendar dates the user already has a slot on within [start, end]."""
    from datetime import timedelta
    dates = set()
    qs = user.get_timeslots_objs(start, end)
    if slot_type_pks is not None:
        qs = qs.filter(slot_type_id__in=slot_type_pks)
    for slot in qs:
        d, last = slot.start.date(), slot.end.date()
        while d <= last:
            dates.add(d)
            d += timedelta(days=1)
    return dates


def working_day_runs(user, start, end, occupied):
    """Runs of consecutive bookable working days in [start, end]. A day is
    bookable if it's a working day (org business days), not a holiday, and not in
    `occupied`. Non-working days DON'T break a run (a slot may span weekends); an
    occupied working day does. Returns [(run_start_date, run_end_date), ...]."""
    from datetime import timedelta
    org = user.unit_memberships.first()
    business_days = (
        org.unit.businessHours_days if org and org.unit.businessHours_days
        else [1, 2, 3, 4, 5]
    )
    holidays = set(
        Holiday.objects.filter(
            country=user.country, date__gte=start.date(), date__lte=end.date()
        ).values_list("date", flat=True)
    )
    runs = []
    run_start = run_end = None
    cur, last = start.date(), end.date()
    while cur <= last:
        # Their scheme: Sunday==0, Monday==1 … matches (weekday()+1) for Mon-Fri.
        if (cur.weekday() + 1) in business_days and cur not in holidays:
            if cur not in occupied:
                if run_start is None:
                    run_start = cur
                run_end = cur
            elif run_start is not None:
                runs.append((run_start, run_end))
                run_start = run_end = None
        cur += timedelta(days=1)
    if run_start is not None:
        runs.append((run_start, run_end))
    return runs


def _slot_dt(user, day, which):
    """Combine a date with the user's working start/end time (tz-aware)."""
    from datetime import datetime
    from django.utils import timezone
    wh = user.get_working_hours()
    t = wh["start"] if which == "start" else wh["end"]
    return datetime.combine(day, t).replace(tzinfo=timezone.get_current_timezone())


def _apply_phase_role_assignment(request, phase, user, form):
    """Set the scheduled user as the phase's project lead / report author when the
    booking modal's opt-in checkboxes are ticked. No-op if already assigned to them."""
    changed = []
    if form.cleaned_data.get("set_as_lead") and phase.project_lead_id != user.pk:
        phase.project_lead = user
        changed.append("Project Lead")
    if form.cleaned_data.get("set_as_author") and phase.report_author_id != user.pk:
        phase.report_author = user
        changed.append("Report Author")
    if changed:
        phase.save()
        log_system_activity(
            phase,
            "{} assigned as {} while scheduling".format(user, ", ".join(changed)),
            author=request.user,
        )


def _create_delivery_single(request, base, force):
    """Single-user delivery create with the overlap chooser (around/over/
    destructive). `base` is the unsaved slot for the whole requested range."""
    # Non-overlap pre-checks (framework / onboarding / phase-scope). Overlaps are
    # handled below via the chooser, so skip them here.
    ev = _evaluate_delivery_slot(base, request, force, check_overlaps=False)
    if ev["failed"] and not (force and ev["can_bypass"]):
        return {
            "form_is_valid": False,
            "logic_checks_failed": True,
            "logic_checks_can_bypass": ev["can_bypass"],
            "logic_checks_feedback": ev["feedback"],
        }
    overrides = list(ev.get("overrides", []))

    overlaps = base.overlapping_slots()
    overlap_mode = request.POST.get("overlap_mode")

    if overlaps.exists() and not overlap_mode:
        counts = {
            "unavailable": overlaps.filter(slot_type__is_working=False).count(),
            "delivery": overlaps.filter(slot_type_id=DefaultTimeSlotTypes.DELIVERY).count(),
            "project": overlaps.filter(slot_type_id=DefaultTimeSlotTypes.INTERNAL_PROJECT).count(),
        }
        counts["internal"] = (
            overlaps.count() - counts["unavailable"] - counts["delivery"] - counts["project"]
        )
        return {
            "form_is_valid": False,
            "needs_overlap_choice": True,
            "logic_checks_failed": True,
            "logic_checks_feedback": loader.render_to_string(
                "partials/scheduler/logicchecks/overlap_choice.html",
                {"slot": base, "counts": counts}, request=request),
        }

    def _clone(day_start, day_end):
        return TimeSlot(
            user=base.user, phase=base.phase, slot_type=base.slot_type,
            deliveryRole=base.deliveryRole, is_onsite=base.is_onsite,
            start=day_start, end=day_end,
        )

    if overlap_mode == "around":
        occupied = _occupied_dates(base.user, base.start, base.end)
        runs = working_day_runs(base.user, base.start, base.end, occupied)
        saved = []
        for run_start, run_end in runs:
            clone = _clone(_slot_dt(base.user, run_start, "start"),
                           _slot_dt(base.user, run_end, "end"))
            clone.save()
            saved.append(clone)
        created = len(runs)
        return {
            "form_is_valid": True,
            "_saved_slots": saved,
            "_overrides": overrides,
            "summary": (
                "Booked {} slot{} around existing commitments.".format(created, "" if created == 1 else "s")
                if created else "No free working days in that range — nothing booked."
            ),
        }

    if overlap_mode == "destructive":
        cleared_types = [DefaultTimeSlotTypes.DELIVERY, DefaultTimeSlotTypes.INTERNAL_PROJECT]
        # Snapshot what's about to be deleted/split so the same ScheduleAction
        # can restore it on undo (clear_timeslots_in_range only deletes and
        # creates fragments, never edits in place).
        doomed = (
            base.user.timeslots.filter(
                start__lt=base.end, end__gt=base.start, slot_type_id__in=cleared_types
            ).exclude(TimeSlot.rm_managed_q())
        )
        # Only bookings the scheduler may change can be cleared: clearing a
        # borrowed person's work for another unit would delete that unit's
        # schedule (and they can't see it to know what they removed).
        blocked = [s for s in doomed if not _can_schedule_slot(request.user, s)]
        if blocked:
            return {
                "form_is_valid": False,
                "logic_checks_failed": True,
                "logic_checks_can_bypass": False,
                "logic_checks_feedback": loader.render_to_string(
                    "partials/scheduler/logicchecks/clear_not_allowed.html",
                    {"count": len(blocked)}, request=request),
            }
        cleared = [schedule_history.snapshot(s) for s in doomed]
        if cleared:
            _note_override(overrides, "cleared {} booking{}".format(
                len(cleared), "" if len(cleared) == 1 else "s"))
        _affected, fragments = base.user.clear_timeslots_in_range(
            base.start, base.end, slot_type_pks=cleared_types,
        )
        base.save()
        return {
            "form_is_valid": True,
            "_saved_slots": [base] + list(fragments),
            "_cleared": cleared,
            "_overrides": overrides,
            "summary": "Cleared overlapping delivery/project work and booked the range.",
        }

    # over (default) — book the whole range on top of existing slots
    if overlaps.exists():
        _note_override(overrides, _overlap_label(overlaps) + " (booked over)")
    base.save()
    return {"form_is_valid": True, "_saved_slots": [base], "_overrides": overrides}


@unit_permission_required_or_403("jobtracker.can_schedule_job")
def create_scheduler_internal_slot(request):
    """Creates an Internal type of TimeSlot

    Args:
        request (request): Django request

    Returns:
        JsonResponse: _description_
    """
    data = {"logic_checks_feedback": ""}
    start = clean_datetime(request.GET.get("start", None))
    end = clean_datetime(request.GET.get("end", None))

    users = _selected_users(request)
    resource = users[0] if users else None

    # The decorator only proves the caller can schedule *some* unit; verify they
    # may schedule every target user's unit before creating slots for them.
    _verify_users_schedulable(request, users)

    if request.method == "POST":
        form = NonDeliveryTimeSlotModalForm(
            request.POST, start=start, end=end, resource=resource
        )
        if form.is_valid():
            base = form.save(commit=False)

            def build_slot(u):
                return TimeSlot(
                    user=u,
                    phase=base.phase,
                    project=base.project,
                    slot_type=base.slot_type,
                    deliveryRole=base.deliveryRole,
                    is_onsite=base.is_onsite,
                    start=base.start,
                    end=base.end,
                )

            # Internal/leave slots have no logic checks — straight batch create.
            data = _run_batch_create(request, users, build_slot, None, None)
            _record_created(request, data)
        else:
            data = {"form_is_valid": False}
    else:
        form = NonDeliveryTimeSlotModalForm(start=start, end=end, resource=resource)

    context = {
        "form": form,
        "batch_users": users if len(users) > 1 else None,
        "single_user": users[0] if len(users) == 1 else None,
    }
    data["html_form"] = loader.render_to_string(
        "jobtracker/modals/job_slot_create.html", context, request=request
    )
    return JsonResponse(data)


@unit_permission_required_or_403("jobtracker.can_schedule_job")
def create_scheduler_project_slot(request):
    """Creates a Project type of TimeSlot

    Args:
        request (request): Django request

    Returns:
        JsonResponse: _description_
    """
    data = {"logic_checks_feedback": ""}
    start = clean_datetime(request.GET.get("start", None))
    end = clean_datetime(request.GET.get("end", None))
    project_id = clean_int(request.GET.get("project", None))

    users = _selected_users(request)
    user = users[0] if users else None
    project = get_object_or_404(Project, pk=project_id) if project_id else None

    # Re-verify the target project's unit (the decorator only proves the caller
    # can schedule some unit).
    _verify_unit_schedulable(request, getattr(project, "unit", None))

    if request.method == "POST":
        force = schedule_history.is_forced(request.POST.get("force"))
        form = ProjectTimeSlotModalForm(
            request.POST,
            start=start,
            end=end,
            user=user,
            project=project,
        )
        if form.is_valid():
            base = form.save(commit=False)
            # The project may come from POST (no project param) — verify its unit.
            _verify_slot_unit_access(request, base)

            def build_slot(u):
                return TimeSlot(
                    user=u,
                    phase=base.phase,
                    project=base.project,
                    slot_type=base.slot_type,
                    deliveryRole=base.deliveryRole,
                    is_onsite=base.is_onsite,
                    start=base.start,
                    end=base.end,
                )

            data = _run_batch_create(request, users, build_slot, _evaluate_project_slot, force)
            _record_created(request, data)
        else:
            data = {"form_is_valid": False}
    else:
        form = ProjectTimeSlotModalForm(
            start=start,
            end=end,
            user=user,
            project=project,
        )

    context = {"form": form, "batch_users": users if len(users) > 1 else None}
    data["html_form"] = loader.render_to_string(
        "jobtracker/modals/project_slot_create.html", context, request=request
    )
    return JsonResponse(data)


@unit_permission_required_or_403("jobtracker.can_schedule_job")
def create_scheduler_phase_slot(request):
    """Creates a Phase type of TimeSlot

    Args:
        request (request): Django request

    Returns:
        JsonResponse: _description_
    """
    data = {"logic_checks_feedback": ""}
    start = clean_datetime(request.GET.get("start", None))
    end = clean_datetime(request.GET.get("end", None))
    job_id = clean_int(request.GET.get("job", None))
    phase_id = clean_int(request.GET.get("phase", None))

    users = _selected_users(request)
    user = users[0] if users else None

    if job_id:
        job = get_object_or_404(Job, pk=job_id)
        phase = get_object_or_404(Phase, pk=phase_id, job=job) if phase_id else None
    else:
        job = None
        phase = None

    # Re-verify the target job's unit — the decorator only proves the caller can
    # schedule some unit, and job/phase come from request params. Also guards the
    # phase-lead / report-author assignment side effect below.
    _verify_unit_schedulable(request, getattr(job, "unit", None))

    single = len(users) == 1
    if request.method == "POST":
        force = schedule_history.is_forced(request.POST.get("force"))
        form = DeliveryTimeSlotModalForm(
            request.POST, start=start, end=end, user=user, phase=phase, job=job, single=single
        )
        if form.is_valid():
            base = form.save(commit=False)
            # The phase may come from POST (no job param) — verify its unit too.
            _verify_slot_unit_access(request, base)

            if len(users) > 1:
                def build_slot(u):
                    return TimeSlot(
                        user=u,
                        phase=base.phase,
                        slot_type=base.slot_type,
                        deliveryRole=base.deliveryRole,
                        is_onsite=base.is_onsite,
                        start=base.start,
                        end=base.end,
                    )

                data = _run_batch_create(request, users, build_slot, _evaluate_delivery_slot, force)
            else:
                # Single resource → offer around / over / destructive on overlaps.
                data = _create_delivery_single(request, base, force)
                # Optionally assign the scheduled user as phase lead / report author.
                if data.get("form_is_valid") and base.phase_id and base.user_id:
                    _apply_phase_role_assignment(request, base.phase, base.user, form)
            _record_created(request, data)
        else:
            data = {"form_is_valid": False}
    else:
        form = DeliveryTimeSlotModalForm(
            start=start, end=end, user=user, phase=phase, job=job, single=single
        )

    context = {
        "form": form,
        "batch_users": users if len(users) > 1 else None,
        "single_user": users[0] if len(users) == 1 else None,
    }
    data["html_form"] = loader.render_to_string(
        "jobtracker/modals/job_slot_create.html", context, request=request
    )
    return JsonResponse(data)


@unit_permission_required_or_403("jobtracker.can_schedule_job")
def create_scheduler_comment(request):
    """Creates a TimeSlotComment

    Args:
        request (request): Django request

    Returns:
        JsonResponse: _description_
    """
    data = {"logic_checks_feedback": ""}
    start = clean_datetime(request.GET.get("start", None))
    end = clean_datetime(request.GET.get("end", None))

    users = _selected_users(request)
    resource = users[0] if users else None

    # Comments are user-owned; verify the caller may schedule each target user.
    _verify_users_schedulable(request, users)

    if request.method == "POST":
        form = CommentTimeSlotModalForm(
            request.POST, start=start, end=end, resource=resource
        )
        if form.is_valid():
            base = form.save(commit=False)

            def build_slot(u):
                return TimeSlotComment(
                    user=u,
                    comment=base.comment,
                    start=base.start,
                    end=base.end,
                    created_by=request.user,
                    unit=comment_scheduling_unit(request.user, u),
                )

            data = _run_batch_create(request, users, build_slot, None, None)
            _record_created(request, data)
        else:
            data = {"form_is_valid": False}
    else:
        form = CommentTimeSlotModalForm(start=start, end=end, resource=resource)

    context = {"form": form, "batch_users": users if len(users) > 1 else None}
    data["html_form"] = loader.render_to_string(
        "jobtracker/modals/job_slot_comment.html", context, request=request
    )
    return JsonResponse(data)


def _range_days(request, user, start, end):
    """The selected scheduler range as ``(first_day, last_day)``.

    The timeline sends the days that were clicked (``first_day`` /
    ``last_day``, in the viewer's calendar) and those days are used for
    everyone. Without them the days are read from the ``start``/``end``
    instants in ``user``'s own timezone."""
    first = clean_date(request.GET.get("first_day"))
    last = clean_date(request.GET.get("last_day"))
    if first is None or last is None:
        first = schedule_tidy.local_day(user, start)
        last = schedule_tidy.local_day(user, end)
    return (first, last) if first <= last else (last, first)


def _range_scope(request):
    """Phases a job/phase-scoped schedule page restricts a range tool to."""
    job_id = clean_int(request.GET.get("job") or request.POST.get("job"))
    phase_id = clean_int(request.GET.get("phase") or request.POST.get("phase"))
    if phase_id:
        return Phase.objects.filter(pk=phase_id)
    if job_id:
        return Phase.objects.filter(job_id=job_id)
    return None


class _SchedulePerms:
    """``_can_schedule_slot`` with each unit's answer worked out once (a
    range tool asks for every slot of every person)."""

    def __init__(self, user):
        self.user = user
        self._units = {}
        self._members = {}

    def _allowed(self, unit):
        key = unit.pk if unit is not None else None
        if key not in self._units:
            if unit is None:
                self._units[key] = self.user.has_perm("jobtracker.can_schedule_job")
            else:
                self._units[key] = self.user.has_perm("jobtracker.can_schedule_job", unit)
        return self._units[key]

    def _slot_units(self, slot):
        if getattr(slot, "phase", None) or getattr(slot, "project", None):
            return _slot_units(slot)
        if slot.user_id not in self._members:
            self._members[slot.user_id] = _slot_units(slot)
        return self._members[slot.user_id]

    def can_schedule(self, slot):
        units = self._slot_units(slot)
        allowed = any(self._allowed(u) for u in units) if units else self._allowed(None)
        if allowed and isinstance(slot, TimeSlotComment):
            from ..silo import SiloViewer

            allowed = SiloViewer(self.user).comment_ok(slot)
        return allowed


def _range_windows(request, users, start, end):
    """``{user_pk: (first_day, last_day, lo, hi)}`` for a range tool: each
    person's days and the instants bounding them in their timezone."""
    from django.db.models import prefetch_related_objects
    from chaotica_utils.utils.leave import prime_holidays

    prefetch_related_objects(users, "unit_memberships__unit")
    prime_holidays(users)
    windows = {}
    for resource in users:
        first, last = _range_days(request, resource, start, end)
        lo, hi = schedule_tidy.WorkingCalendar(resource).whole_days(first, last)
        windows[resource.pk] = (first, last, lo, hi)
    return windows


def _in_window(obj, windows):
    _first, _last, lo, hi = windows[obj.user_id]
    return obj.start < hi and obj.end > lo


def _range_slots(request, windows, scope_phases, perms):
    """Slots a range tool may change, and what it must leave alone.

    Returns ``(slots_by_user, kept)``: ``kept`` maps a reason to a count.
    Resource Manager-owned slots, leave (owned by its leave request),
    bookings on work the requester can't schedule and bookings on finished
    or closed phases are never changed."""
    lo = min(w[2] for w in windows.values())
    hi = max(w[3] for w in windows.values())
    qs = TimeSlot.objects.filter(user_id__in=windows.keys(), start__lt=hi, end__gt=lo)
    if scope_phases is not None:
        qs = qs.filter(phase__in=scope_phases)
    rm_managed = set(qs.filter(TimeSlot.rm_managed_q()).values_list("pk", flat=True))
    rows = [
        s
        for s in qs.select_related("phase__job__unit", "project__unit", "slot_type", "user")
        .order_by("user_id", "start")
        if _in_window(s, windows)
    ]
    kept = {"rm_managed": 0, "leave": 0, "not_schedulable": 0, "locked": 0}
    candidates = []
    for slot in rows:
        if slot.pk in rm_managed:
            kept["rm_managed"] += 1
        elif slot.slot_type_id == DefaultTimeSlotTypes.LEAVE:
            kept["leave"] += 1
        else:
            candidates.append(slot)
    reschedulable = set(
        Phase.objects.filter(
            Phase.reschedulable_q(), pk__in={s.phase_id for s in candidates if s.phase_id}
        ).values_list("pk", flat=True)
    )
    slots_by_user = {pk: [] for pk in windows}
    for slot in candidates:
        if not perms.can_schedule(slot):
            kept["not_schedulable"] += 1
        elif slot.phase_id and slot.phase_id not in reschedulable:
            kept["locked"] += 1
        else:
            slots_by_user[slot.user_id].append(slot)
    return slots_by_user, kept


def _plan_rows(plan, users):
    """The plan as rows for ``range_plan.html``, with each person's times in
    their own timezone (named when it isn't the viewer's)."""
    from django.utils import timezone as dj_tz

    viewer_tz = dj_tz.get_current_timezone_name()
    by_pk = {u.pk: u for u in users}
    cals = {}
    fmt = "%a %-d %b %H:%M"

    def cal_for(user_id):
        if user_id not in cals:
            cals[user_id] = schedule_tidy.WorkingCalendar(by_pk[user_id])
        return cals[user_id]

    rows = []
    for item, pieces in plan:
        cal = cal_for(item.user_id)
        span = lambda a, b: "{} \u2013 {}".format(cal.local(a).strftime(fmt), cal.local(b).strftime(fmt))
        tz_name = str(cal.tz)
        rows.append(
            {
                "item": item,
                "user": by_pk[item.user_id],
                "tz": tz_name if tz_name != viewer_tz else "",
                "was": span(item.start, item.end),
                "pieces": [span(a, b) for a, b in pieces],
            }
        )
    return rows


def _lock_live(plan):
    """The plan items still as planned, locked until the transaction ends.

    A second submit of the same plan waits here for the first to finish,
    then finds its rows gone (or moved) and skips them. Returns a set of
    ``(model, pk)``."""
    live = set()
    for model in (TimeSlot, TimeSlotComment):
        items = [item for item, _ in plan if isinstance(item, model)]
        if not items:
            continue
        current = {
            pk: (start, end)
            for pk, start, end in model.objects.select_for_update()
            .filter(pk__in=[i.pk for i in items])
            .values_list("pk", "start", "end")
        }
        live |= {(model, i.pk) for i in items if current.get(i.pk) == (i.start, i.end)}
    return live


def _apply_plan(request, plan, action_type):
    """Carry out ``[(item, pieces), ...]`` as one transaction and record one
    undoable action. Phase dates are refreshed once per phase at the end, and
    how they moved is queued as messages (the page reloads).

    Returns the number of items changed."""
    from ..models.timeslot import deferred_phase_dates

    dates = _phase_date_snapshots(
        [getattr(item, "phase_id", None) for item, _ in plan]
    )
    before, created = [], []
    with transaction.atomic():
        with deferred_phase_dates():
            live = _lock_live(plan)
            for item, pieces in plan:
                if (type(item), item.pk) not in live:
                    continue
                before.append(schedule_history._snap(item))
                created.extend(schedule_tidy.replace_with_pieces(item, pieces))
        if before:
            schedule_history.record(
                request.user,
                action_type,
                before,
                [schedule_history._snap(obj) for obj in created],
            )
    _announce_phase_date_changes(request, dates)
    return len(before)


@unit_permission_required_or_403("jobtracker.can_schedule_job")
def clear_scheduler_range(request):
    """Clear whole days from people's schedules.

    Days are each person's own calendar days. Bookings that run past the
    range are trimmed (the pieces left keep to working time); ones inside it
    go. One undoable action is recorded. Leave, Resource Manager-owned
    slots, bookings the requester can't schedule and bookings on finished
    phases are kept. On a job/phase schedule page only that job/phase's
    bookings are cleared, and comments are left alone.
    """
    data = dict()
    start = clean_datetime(request.GET.get("start", None))
    end = clean_datetime(request.GET.get("end", None))
    users = _selected_users(request)
    if start is None or end is None or not users:
        return HttpResponseBadRequest()

    scope_phases = _range_scope(request)

    # Verify requester can schedule for each resource's units
    _verify_users_schedulable(request, users)

    perms = _SchedulePerms(request.user)
    windows = _range_windows(request, users, start, end)
    slots_by_user, kept_total = _range_slots(request, windows, scope_phases, perms)

    comments_by_user = {pk: [] for pk in windows}
    hidden_comment_count = 0
    # Comments aren't job/phase-bound: only an unscoped clear touches them.
    if scope_phases is None:
        lo = min(w[2] for w in windows.values())
        hi = max(w[3] for w in windows.values())
        for c in (
            TimeSlotComment.objects.filter(user_id__in=windows.keys(), start__lt=hi, end__gt=lo)
            .select_related("unit__category", "user")
            .order_by("user_id", "start")
        ):
            if not _in_window(c, windows):
                continue
            # Another silo's comments are neither shown nor cleared (D15).
            if perms.can_schedule(c):
                comments_by_user[c.user_id].append(c)
            else:
                hidden_comment_count += 1

    plan = []
    for resource in users:
        first, last, _lo, _hi = windows[resource.pk]
        items = slots_by_user[resource.pk] + comments_by_user[resource.pk]
        plan += schedule_tidy.plan_clear(resource, first, last, items)

    if request.method == "POST":
        if request.POST.get("user_action") == "approve_action":
            changed = _apply_plan(request, plan, ScheduleActionType.CLEAR) if plan else 0
            if changed < len(plan):
                messages.warning(
                    request,
                    "Some bookings had already changed, so {} of {} were cleared.".format(
                        changed, len(plan)
                    ),
                )
            data["form_is_valid"] = True
        else:
            data["form_is_valid"] = False

    rows = _plan_rows(plan, users)
    context = {
        "start": min(w[0] for w in windows.values()),
        "end": max(w[1] for w in windows.values()),
        "resource": users[0] if len(users) == 1 else None,
        "users": users,
        "batch": len(users) > 1,
        "plan": plan,
        "timeslots": [r for r in rows if isinstance(r["item"], TimeSlot)],
        "comment_plan": [r for r in rows if isinstance(r["item"], TimeSlotComment)],
        "rm_managed_count": kept_total.get("rm_managed", 0),
        "leave_count": kept_total.get("leave", 0),
        "locked_count": kept_total.get("locked", 0),
        "not_schedulable_count": kept_total.get("not_schedulable", 0),
        "hidden_comment_count": hidden_comment_count,
    }
    data["html_form"] = loader.render_to_string(
        "jobtracker/modals/clear_timeslot_range.html", context, request=request
    )
    return JsonResponse(data)


@unit_permission_required_or_403("jobtracker.can_schedule_job")
def tidy_scheduler_range(request):
    """Tidy people's bookings over a range of days.

    Splits bookings so they don't cover the person's non-working days
    (weekends, or whatever their unit doesn't work, and public holidays) or
    time they're on leave or otherwise unavailable. GET previews what each
    booking becomes; POST with ``user_action=approve_action`` applies it as
    one undoable action. Keeps to the same rules as Clear range: leave, RM
    slots, other units' work and finished phases are never changed.
    """
    data = dict()
    start = clean_datetime(request.GET.get("start", None))
    end = clean_datetime(request.GET.get("end", None))
    users = _selected_users(request)
    if start is None or end is None or not users:
        return HttpResponseBadRequest()
    scope_phases = _range_scope(request)
    _verify_users_schedulable(request, users)

    perms = _SchedulePerms(request.user)
    windows = _range_windows(request, users, start, end)
    slots_by_user, kept_total = _range_slots(request, windows, scope_phases, perms)

    lo = min(w[2] for w in windows.values())
    hi = max(w[3] for w in windows.values())
    unavailable_by_user = {pk: [] for pk in windows}
    for u in TimeSlot.objects.filter(
        user_id__in=windows.keys(), start__lt=hi, end__gt=lo, slot_type__is_working=False
    ):
        if _in_window(u, windows):
            unavailable_by_user[u.user_id].append(u)

    plan = []
    for resource in users:
        first, last, _lo, _hi = windows[resource.pk]
        working = [s for s in slots_by_user[resource.pk] if s.slot_type.is_working]
        plan += schedule_tidy.plan_tidy(
            resource, first, last, working, unavailable_by_user[resource.pk]
        )

    if request.method == "POST":
        if request.POST.get("user_action") == "approve_action":
            changed = _apply_plan(request, plan, ScheduleActionType.BATCH) if plan else 0
            if changed:
                messages.success(
                    request, "Tidied {} booking{}.".format(changed, pluralize(changed))
                )
            if changed < len(plan):
                messages.warning(
                    request,
                    "{} booking{} had already changed and {} left alone.".format(
                        len(plan) - changed,
                        pluralize(len(plan) - changed),
                        pluralize(len(plan) - changed, "was,were"),
                    ),
                )
            data["form_is_valid"] = True
        else:
            data["form_is_valid"] = False

    context = {
        "start": min(w[0] for w in windows.values()),
        "end": max(w[1] for w in windows.values()),
        "resource": users[0] if len(users) == 1 else None,
        "users": users,
        "batch": len(users) > 1,
        "plan": _plan_rows(plan, users),
        "rm_managed_count": kept_total.get("rm_managed", 0),
        "locked_count": kept_total.get("locked", 0),
        "not_schedulable_count": kept_total.get("not_schedulable", 0),
    }
    data["html_form"] = loader.render_to_string(
        "jobtracker/modals/tidy_timeslot_range.html", context, request=request
    )
    return JsonResponse(data)


def _rm_managed_response(request):
    """Modal JSON refusing to change a Resource Manager-owned slot."""
    return JsonResponse(
        {
            "form_is_valid": False,
            "error": RM_MANAGED_MESSAGE,
            "html_form": loader.render_to_string(
                "jobtracker/modals/rm_managed.html", {}, request=request
            ),
        }
    )


class _SlotDeletePermissionMixin:
    """Enforce ``can_schedule_job`` on the slot's governing unit before delete.

    The scheduler delete modals are otherwise login-only CBVs (``ChaoticaBaseView``
    is ``LoginRequiredMixin`` only), which would let any authenticated user delete
    any TimeSlot / TimeSlotComment by PK. The auth check stays with
    ``LoginRequiredMixin`` (via ``super().dispatch``); this only adds the missing
    object-level scheduling check for authenticated users."""

    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated:
            obj = self.get_object()
            _verify_slot_unit_access(request, obj)
            if isinstance(obj, TimeSlot) and obj.rm_managed:
                return _rm_managed_response(request)
            if isinstance(obj, TimeSlot) and obj.is_leave():
                # Deleting the slot would delete its leave request with it.
                return JsonResponse({
                    "form_is_valid": False,
                    "error": "Annual leave can't be deleted from the scheduler — "
                    "cancel it via the leave request.",
                })
        return super().dispatch(request, *args, **kwargs)


class JobSlotDeleteView(_SlotDeletePermissionMixin, ChaoticaBaseView, DeleteView):
    """View to delete a slot"""

    model = TimeSlot
    template_name = "jobtracker/modals/job_slot_delete.html"

    def form_valid(self, form):
        slot = self.get_object()
        before = schedule_history.snapshot(slot)
        dates = _phase_date_snapshots([slot.phase_id])
        response = super().form_valid(form)
        schedule_history.record_deletes(self.request.user, [before])
        # Deletes are triggered over AJAX from the schedule modal — hand back JSON
        # so the client can close the modal and refresh in place (not a redirect);
        # it shows the date changes itself.
        if self.request.headers.get("x-requested-with") == "XMLHttpRequest":
            return JsonResponse(
                {"form_is_valid": True, "date_changes": _phase_date_changes(dates)}
            )
        _announce_phase_date_changes(self.request, dates)
        return response

    def get_success_url(self):
        if "slug" in self.kwargs:
            slug = self.kwargs["slug"]
            return reverse_lazy("job_schedule", kwargs={"slug": slug})
        else:
            return reverse_lazy("view_scheduler")

    def get_context_data(self, **kwargs):
        context = super(JobSlotDeleteView, self).get_context_data(**kwargs)
        if "slug" in self.kwargs:
            context["job"] = get_object_or_404(Job, slug=self.kwargs["slug"])
        return context


class SlotCommentDeleteView(_SlotDeletePermissionMixin, ChaoticaBaseView, DeleteView):
    """View to delete a slot"""

    model = TimeSlotComment
    template_name = "jobtracker/modals/job_slot_comment_delete.html"

    def form_valid(self, form):
        before = schedule_history.snapshot_comment(self.get_object())
        response = super().form_valid(form)
        schedule_history.record_deletes(self.request.user, [before])
        if self.request.headers.get("x-requested-with") == "XMLHttpRequest":
            return JsonResponse({"form_is_valid": True})
        return response

    def get_success_url(self):
        return reverse_lazy("view_scheduler")


class ProjectSlotDeleteView(_SlotDeletePermissionMixin, ChaoticaBaseView, DeleteView):
    """View to delete a slot"""

    model = TimeSlot
    template_name = "jobtracker/modals/project_slot_delete.html"

    def form_valid(self, form):
        before = schedule_history.snapshot(self.get_object())
        response = super().form_valid(form)
        schedule_history.record_deletes(self.request.user, [before])
        # AJAX delete from the scheduler modal — return JSON so the client closes
        # the modal in place instead of following a redirect to the project page
        # (that background GET was hanging when the origin is https on an http port).
        if self.request.headers.get("x-requested-with") == "XMLHttpRequest":
            return JsonResponse({"form_is_valid": True})
        return response

    def get_success_url(self):
        if "slug" in self.kwargs:
            slug = self.kwargs["slug"]
            return reverse_lazy("project_detail", kwargs={"slug": slug})
        else:
            return reverse_lazy("view_scheduler")

    def get_context_data(self, **kwargs):
        context = super(ProjectSlotDeleteView, self).get_context_data(**kwargs)
        if "slug" in self.kwargs:
            context["project"] = get_object_or_404(Project, slug=self.kwargs["slug"])
        return context


def get_schedule_utilisation(job, phase=None):
    """Structured scoped-vs-scheduled matrix for the Utilisation widget.

    Returns {"phases": [row, ...], "grand_total": {...}|None, "hours_in_day": Decimal}
    where each row = {phase, status, confirmed, needs_attention, roles: [...],
    total: {...}, milestone: {...}}. Centralises the maths so the template can
    show scoped / scheduled / REMAINING / % + confirmed-vs-tentative + deadlines
    without per-role template tags.
    """
    from decimal import Decimal
    from datetime import datetime
    from django.utils import timezone

    phases = [phase] if phase is not None else list(job.phases.all())
    hours_in_day = phase.get_hours_in_day() if phase is not None else job.get_hours_in_day()
    today = timezone.now().date()
    required = getattr(
        TimeSlotDeliveryRole, "REQUIRED_ALLOCATIONS",
        (TimeSlotDeliveryRole.DELIVERY, TimeSlotDeliveryRole.QA),
    )

    def days(h):
        return round(h / hours_in_day, 2) if hours_in_day else Decimal(0)

    def money(h):
        return round(h, 2)

    phase_rows = []
    gt_scoped = gt_scheduled = gt_confirmed = gt_tentative = Decimal(0)

    for ph in phases:
        ph_confirmed = ph.status >= PhaseStatuses.SCHEDULED_CONFIRMED
        roles = []
        for role_id, label in TimeSlotDeliveryRole.CHOICES:
            if role_id == TimeSlotDeliveryRole.NA:
                continue
            scoped = ph.get_total_scoped_by_type(role_id)
            scheduled = ph.get_total_scheduled_by_type(role_id)
            if scoped <= 0 and scheduled <= 0:
                continue
            remaining = scoped - scheduled
            roles.append({
                "role_id": role_id, "role_name": label,
                "scoped_h": money(scoped), "scheduled_h": money(scheduled), "remaining_h": money(remaining),
                "scoped_d": days(scoped), "scheduled_d": days(scheduled), "remaining_d": days(remaining),
                "perc": ph.get_slot_type_usage_perc(role_id),
            })

        ph_scoped = ph.get_total_scoped_hours()
        ph_scheduled = ph.get_total_scheduled_hours()
        ph_conf_h = ph_scheduled if ph_confirmed else Decimal(0)
        ph_tent_h = Decimal(0) if ph_confirmed else ph_scheduled
        total = {
            "scoped_h": money(ph_scoped), "scheduled_h": money(ph_scheduled),
            "remaining_h": money(ph_scoped - ph_scheduled),
            "scoped_d": days(ph_scoped), "scheduled_d": days(ph_scheduled),
            "remaining_d": days(ph_scoped - ph_scheduled),
            "perc": ph.get_total_scheduled_perc(),
            "confirmed_h": money(ph_conf_h), "tentative_h": money(ph_tent_h),
        }

        d = ph.delivery_date
        if isinstance(d, datetime):
            d = d.date()
        milestone = {
            "delivery_date": ph.delivery_date,
            "due_to_techqa": ph.due_to_techqa,
            "due_to_presqa": ph.due_to_presqa,
            "days_to_delivery": (d - today).days if d else None,
            "is_delivery_late": ph.is_delivery_late,
        }

        needs_attention = bool(ph.is_delivery_late) or any(
            r["role_id"] in required and r["scoped_h"] > 0 and r["scheduled_h"] <= 0
            for r in roles
        )

        phase_rows.append({
            "phase": ph, "status": ph.status, "confirmed": ph_confirmed,
            "needs_attention": needs_attention, "roles": roles,
            "total": total, "milestone": milestone,
        })
        gt_scoped += ph_scoped
        gt_scheduled += ph_scheduled
        gt_confirmed += ph_conf_h
        gt_tentative += ph_tent_h

    grand_total = None
    if phase is None:
        grand_total = {
            "scoped_h": money(gt_scoped), "scheduled_h": money(gt_scheduled),
            "remaining_h": money(gt_scoped - gt_scheduled),
            "scoped_d": days(gt_scoped), "scheduled_d": days(gt_scheduled),
            "remaining_d": days(gt_scoped - gt_scheduled),
            "perc": round(100 * gt_scheduled / gt_scoped, 1) if gt_scoped > 0 else 0,
            "confirmed_h": money(gt_confirmed), "tentative_h": money(gt_tentative),
        }

    return {"phases": phase_rows, "grand_total": grand_total, "hours_in_day": hours_in_day}


# Moved to selectors; re-exported for existing importers.
from ..selectors.schedule import (  # noqa: E402,F401
    TEAM_CAPACITY_ROLES,
    build_team_rows,
    get_user_phase_breakdown,
    get_user_schedule_breakdown,
)


def _get_clear_queryset(job, phase, clear_type, clear_id):
    """Build the TimeSlot queryset for a clear operation."""
    if phase:
        qs = TimeSlot.objects.filter(phase=phase)
    else:
        qs = TimeSlot.objects.filter(phase__job=job)

    if clear_type == "user" and clear_id:
        qs = qs.filter(user_id=clear_id)
    elif clear_type == "role" and clear_id is not None:
        qs = qs.filter(deliveryRole=clear_id)

    return qs


def _get_clear_description(clear_type, clear_id, job, phase):
    """Build a human-readable description of what will be cleared."""
    scope = str(phase) if phase else str(job)
    if clear_type == "user" and clear_id:
        user = User.objects.filter(pk=clear_id).first()
        user_name = str(user) if user else "Unknown"
        return f"all slots for {user_name} on {scope}"
    elif clear_type == "role" and clear_id is not None:
        role_name = dict(TimeSlotDeliveryRole.CHOICES).get(clear_id, "Unknown")
        return f"all {role_name} slots on {scope}"
    else:
        return f"all slots on {scope}"


def _delete_slots(request, slots, before):
    """Delete ``slots`` as one transaction and record one CLEAR action;
    each phase's dates are refreshed once at the end."""
    from ..models.timeslot import deferred_phase_dates

    with transaction.atomic():
        with deferred_phase_dates():
            for s in slots:
                s.delete()
        schedule_history.record_deletes(
            request.user, before, action_type=ScheduleActionType.CLEAR
        )


@job_permission_required_or_403("jobtracker.can_schedule_job", (Job, "slug", "slug"))
def clear_job_schedule(request, slug):
    """Clear timeslots for a job schedule. GET returns count, POST performs deletion."""
    VALID_CLEAR_TYPES = ("all", "user", "role")
    job = get_object_or_404(Job, slug=slug)
    clear_type = request.GET.get("clear_type", "all") if request.method == "GET" else request.POST.get("clear_type", "all")
    if clear_type not in VALID_CLEAR_TYPES:
        return HttpResponseBadRequest("Invalid clear_type")
    clear_id = clean_int(request.GET.get("clear_id") if request.method == "GET" else request.POST.get("clear_id"))

    qs = _get_clear_queryset(job, None, clear_type, clear_id)

    if request.method == "POST":
        description = _get_clear_description(clear_type, clear_id, job, None)
        # Iterate + delete() per row so history/logging/phase-status recalc fire
        # (bulk .delete() bypasses them); emit one CLEAR ScheduleAction.
        slots = list(qs.select_related("phase__job", "slot_type", "user"))
        before = [schedule_history.snapshot(s) for s in slots]
        dates = _phase_date_snapshots([s.phase_id for s in slots])
        _delete_slots(request, slots, before)
        # Shown straight away by the scheduler (no page reload here).
        date_changes = _phase_date_changes(dates)
        count = len(before)
        logger.info("Schedule cleared by %s: %d slots — %s", request.user, count, description)
        return JsonResponse({"form_is_valid": True, "deleted": count, "date_changes": date_changes})

    return JsonResponse({
        "count": qs.count(),
        "description": _get_clear_description(clear_type, clear_id, job, None),
    })


@job_permission_required_or_403("jobtracker.can_schedule_job", (Phase, "slug", "slug"))
def clear_phase_schedule(request, job_slug, slug):
    """Clear timeslots for a phase schedule. GET returns count, POST performs deletion."""
    VALID_CLEAR_TYPES = ("all", "user", "role")
    job = get_object_or_404(Job, slug=job_slug)
    phase = get_object_or_404(Phase, job=job, slug=slug)
    clear_type = request.GET.get("clear_type", "all") if request.method == "GET" else request.POST.get("clear_type", "all")
    if clear_type not in VALID_CLEAR_TYPES:
        return HttpResponseBadRequest("Invalid clear_type")
    clear_id = clean_int(request.GET.get("clear_id") if request.method == "GET" else request.POST.get("clear_id"))

    qs = _get_clear_queryset(job, phase, clear_type, clear_id)

    if request.method == "POST":
        description = _get_clear_description(clear_type, clear_id, job, phase)
        slots = list(qs.select_related("phase__job", "slot_type", "user"))
        before = [schedule_history.snapshot(s) for s in slots]
        dates = _phase_date_snapshots([s.phase_id for s in slots])
        _delete_slots(request, slots, before)
        # Shown straight away by the scheduler (no page reload here).
        date_changes = _phase_date_changes(dates)
        count = len(before)
        logger.info("Schedule cleared by %s: %d slots — %s", request.user, count, description)
        return JsonResponse({"form_is_valid": True, "deleted": count, "date_changes": date_changes})

    return JsonResponse({
        "count": qs.count(),
        "description": _get_clear_description(clear_type, clear_id, job, phase),
    })


@job_permission_required_or_403("jobtracker.can_schedule_job", (Job, "slug", "slug"))
def move_job_schedule_slots(request, slug):
    """Move timeslots from one user to another for a job."""
    job = get_object_or_404(Job, slug=slug)
    data = dict()
    scheduled_users = job.team_scheduled()

    unit = job.unit

    if request.method == "POST":
        form = MoveScheduleSlotsForm(request.POST, scheduled_users=scheduled_users, unit=unit, client=job.client)
        if form.is_valid():
            from_user = form.cleaned_data["from_user"]
            to_user = form.cleaned_data["to_user"]
            # Iterate + save() per row so history + logging fire (bulk .update()
            # bypasses them), and emit one MOVE ScheduleAction covering all rows.
            editable, _, notice = _reschedulable(
                job, None, TimeSlot.objects.filter(phase__job=job, user=from_user)
            )
            slots = list(editable)
            if not slots and notice:
                _refuse_locked(form, notice)
                data["form_is_valid"] = False
                return JsonResponse({**data, "html_form": loader.render_to_string(
                    "jobtracker/modals/move_schedule_slots.html",
                    {"form": form, "job": job, "locked_notice": notice}, request=request)})
            before = [schedule_history.snapshot(s) for s in slots]
            for s in slots:
                s.user = to_user
                s.save()
            schedule_history.record(
                request.user, ScheduleActionType.MOVE,
                before, [schedule_history.snapshot(s) for s in slots],
            )
            count = len(slots)
            logger.info("Slots moved by %s: %d slots from %s to %s on job %s", request.user, count, from_user, to_user, job)
            data["form_is_valid"] = True
            data["moved"] = count
        else:
            data["form_is_valid"] = False
    else:
        form = MoveScheduleSlotsForm(scheduled_users=scheduled_users, unit=unit, client=job.client)

    context = {"form": form, "job": job,
               "locked_notice": _reschedulable(job, None, _base_slot_qs(job, None))[2]}
    data["html_form"] = loader.render_to_string(
        "jobtracker/modals/move_schedule_slots.html", context, request=request
    )
    return JsonResponse(data)


@job_permission_required_or_403("jobtracker.can_schedule_job", (Phase, "slug", "slug"))
def move_phase_schedule_slots(request, job_slug, slug):
    """Move timeslots from one user to another for a phase."""
    job = get_object_or_404(Job, slug=job_slug)
    phase = get_object_or_404(Phase, job=job, slug=slug)
    data = dict()
    scheduled_users = phase.team_scheduled()

    unit = job.unit

    if request.method == "POST":
        form = MoveScheduleSlotsForm(request.POST, scheduled_users=scheduled_users, unit=unit, client=job.client)
        if form.is_valid():
            from_user = form.cleaned_data["from_user"]
            to_user = form.cleaned_data["to_user"]
            editable, _, notice = _reschedulable(
                job, phase, phase.timeslots.filter(user=from_user)
            )
            slots = list(editable)
            if not slots and notice:
                _refuse_locked(form, notice)
                data["form_is_valid"] = False
                return JsonResponse({**data, "html_form": loader.render_to_string(
                    "jobtracker/modals/move_schedule_slots.html",
                    {"form": form, "phase": phase, "job": job, "locked_notice": notice},
                    request=request)})
            before = [schedule_history.snapshot(s) for s in slots]
            for s in slots:
                s.user = to_user
                s.save()
            schedule_history.record(
                request.user, ScheduleActionType.MOVE,
                before, [schedule_history.snapshot(s) for s in slots],
            )
            count = len(slots)
            logger.info("Slots moved by %s: %d slots from %s to %s on phase %s", request.user, count, from_user, to_user, phase)
            data["form_is_valid"] = True
            data["moved"] = count
        else:
            data["form_is_valid"] = False
    else:
        form = MoveScheduleSlotsForm(scheduled_users=scheduled_users, unit=unit, client=job.client)

    context = {"form": form, "phase": phase, "job": job,
               "locked_notice": _reschedulable(job, phase, _base_slot_qs(job, phase))[2]}
    data["html_form"] = loader.render_to_string(
        "jobtracker/modals/move_schedule_slots.html", context, request=request
    )
    return JsonResponse(data)


# ---------------------------------------------------------------------------
# Schedule management tools (shift / swap / onsite) — shared job & phase logic
# ---------------------------------------------------------------------------

def _base_slot_qs(job, phase):
    """Delivery-schedule timeslots for a job or a single phase."""
    if phase is not None:
        return phase.timeslots.all()
    return TimeSlot.objects.filter(phase__job=job)


def _reschedulable(job, phase, qs):
    """Apply the booking guard to a bulk schedule tool's slots.

    Returns ``(editable_qs, locked_count, notice)``. A single (locked) phase
    or a closed/completed job locks everything; on an active job only the
    slots on finished phases are left out (a Draft phase's pencilled-in slots
    can still be moved). ``notice`` is a
    user-facing explanation (or ``None``) for the modal.
    """
    if phase is not None:
        reason = phase.booking_block_reason(existing=True)
        if reason:
            return qs.none(), qs.count(), "{} can't be rescheduled. {}".format(phase, reason)
        return qs, 0, None
    if job.status not in JobStatuses.ACTIVE_STATUSES:
        hint = " Reopen the job to change its schedule." if job.status == JobStatuses.COMPLETED else ""
        return qs.none(), qs.count(), "This job is {}, so its schedule can't be changed.{}".format(
            job.get_status_display(), hint
        )
    editable = qs.filter(Q(phase__isnull=True) | Phase.reschedulable_q("phase__"))
    locked = qs.count() - editable.count()
    notice = None
    if locked:
        notice = (
            "{} timeslot{} on phases that are finished will be "
            "left unchanged — reopen a phase to reschedule it.".format(
                locked, "" if locked == 1 else "s"
            )
        )
    return editable, locked, notice


def _refuse_locked(form, notice):
    """Mark a bound bulk-tool form invalid because nothing can be rescheduled."""
    form.add_error(None, notice)


def _phase_date_snapshots(phase_ids):
    """{phase: date_snapshot} for the phases a delete is about to touch."""
    return {
        ph: ph.date_snapshot()
        for ph in Phase.objects.filter(pk__in={p for p in phase_ids if p})
        .select_related("job")
    }


def _phase_date_changes(snapshots):
    """After a delete: one line per phase whose shown dates changed."""
    befores = {ph.pk: before for ph, before in snapshots.items()}
    lines = []
    for ph in Phase.objects.filter(pk__in=befores).select_related("job").order_by("pk"):
        line = ph.describe_date_changes(befores[ph.pk])
        if line:
            lines.append(line)
    return lines


def _announce_phase_date_changes(request, snapshots):
    """Tell the user how phase dates moved (shown after the page reloads)."""
    lines = _phase_date_changes(snapshots)
    for line in lines:
        messages.info(request, "Dates updated for {}".format(line))
    return lines


def _refresh_phase_dates(phase_ids):
    """Re-derive stored phase dates after a bulk slot change."""
    for ph in Phase.objects.filter(pk__in=[p for p in phase_ids if p]):
        ph.save()


class _WorkingCalendar:
    """One person's working days: their unit's business days (as
    ``working_day_runs``) minus holidays for their country or global ones."""

    def __init__(self, user, first, last):
        org = user.unit_memberships.select_related("unit").first()
        if org and org.unit.businessHours_days:
            self.business_days = set(org.unit.businessHours_days)
        else:
            import json

            self.business_days = set(json.loads(config.DEFAULT_WORKING_DAYS))
        self.holidays = set(
            Holiday.objects.filter(
                Q(country=user.country) | Q(country__isnull=True),
                date__gte=first,
                date__lte=last,
            ).values_list("date", flat=True)
        )

    def is_working(self, day):
        # Sunday==0, Monday==1 … matches (weekday()+1) for Mon-Fri.
        return (day.weekday() + 1) in self.business_days and day not in self.holidays

    def count(self, first, last):
        """Working days in [first, last] (inclusive)."""
        from datetime import timedelta

        n, d = 0, first
        while d <= last:
            if self.is_working(d):
                n += 1
            d += timedelta(days=1)
        return n

    def next_working(self, day):
        """``day`` if it's a working day, else the next one."""
        from datetime import timedelta

        for _ in range(366):
            if self.is_working(day):
                return day
            day += timedelta(days=1)
        return day

    def add(self, day, n):
        """The ``n``-th working day after working day ``day`` (n=0 -> day)."""
        from datetime import timedelta

        while n > 0:
            day = self.next_working(day + timedelta(days=1))
            n -= 1
        return day


def _plan_move_to_date(slots, new_start):
    """Re-lay ``slots`` so the earliest starts on ``new_start``, in working days.

    Each slot keeps its offset from the earliest slot and its length, both
    counted in its person's working days, and its start/end times of day; the
    start date snaps forward to that person's next working day. Returns
    ``[(slot, new_start_dt, new_end_dt), ...]``."""
    from datetime import datetime, timedelta
    from django.utils import timezone

    if not slots:
        return []
    local = {s.pk: (timezone.localtime(s.start), timezone.localtime(s.end)) for s in slots}
    anchor = min(st.date() for st, _ in local.values())
    last = max(en.date() for _, en in local.values())
    # Generous window: the re-laid schedule spans about as many calendar days.
    window_last = max(last, new_start) + timedelta(days=(last - anchor).days * 2 + 60)
    window_first = min(anchor, new_start)
    calendars = {}
    plan = []
    for slot in slots:
        cal = calendars.get(slot.user_id)
        if cal is None:
            cal = calendars[slot.user_id] = _WorkingCalendar(slot.user, window_first, window_last)
        st, en = local[slot.pk]
        offset = cal.count(anchor, st.date() - timedelta(days=1)) if st.date() > anchor else 0
        length = max(1, cal.count(st.date(), en.date()))
        start_day = cal.add(cal.next_working(new_start), offset)
        end_day = cal.add(start_day, length - 1)
        tz = timezone.get_current_timezone()
        plan.append((
            slot,
            timezone.make_aware(datetime.combine(start_day, st.time().replace(tzinfo=None)), tz),
            timezone.make_aware(datetime.combine(end_day, en.time().replace(tzinfo=None)), tz),
        ))
    return plan


def _move_overlap_check(request, plan, force, overrides):
    """Overlaps at the destination of a bulk move (ignoring the slots being
    moved). Leave / unavailability blocks; other bookings are a bypassable
    warning. Returns a logic-check data dict, or None."""
    moved_pks = [slot.pk for slot, _s, _e in plan]
    clashes = []
    blocking = False
    for slot, start, end in plan:
        overlaps = (
            TimeSlot.objects.filter(user_id=slot.user_id, end__gt=start, start__lt=end)
            .exclude(pk__in=moved_pks)
            .select_related("slot_type", "user", "phase__job", "project")
        )
        for other in overlaps:
            clashes.append(other)
            if not other.slot_type.is_working:
                blocking = True
    if not clashes:
        return None
    unique = list({c.pk: c for c in clashes}.values())
    if not blocking and force:
        _note_override(overrides, _overlap_label(unique))
        return None
    return {
        "form_is_valid": False,
        "logic_checks_failed": True,
        "logic_checks_can_bypass": not blocking,
        "logic_checks_feedback": loader.render_to_string(
            "partials/scheduler/logicchecks/move_overlaps.html",
            {"clashes": label_slots_for(request.user, unique), "blocking": blocking},
            request=request,
        ),
    }


def _handle_shift(request, job, phase, template):
    from django.db.models import F
    from datetime import timedelta
    from django.utils import timezone

    data = {}
    base, _, notice = _reschedulable(job, phase, _base_slot_qs(job, phase))
    if request.method == "POST":
        form = ScheduleShiftForm(request.POST)
        if form.is_valid() and not base.exists() and notice:
            _refuse_locked(form, notice)
        if form.is_valid() and form.to_date():
            qs = base
            if form.cleaned_data["only_future"]:
                qs = qs.filter(start__date__gte=timezone.now().date())
            slots = list(qs.select_related("user").order_by("start"))
            new_start = form.cleaned_data["new_start"]
            plan = _plan_move_to_date(slots, new_start)
            force = schedule_history.is_forced(request.POST.get("force"))
            overrides = []
            check = _move_overlap_check(request, plan, force, overrides)
            if check:
                check["html_form"] = loader.render_to_string(
                    template,
                    {"form": form, "job": job, "phase": phase, "locked_notice": notice},
                    request=request,
                )
                return JsonResponse(check)
            before = [schedule_history.snapshot(s) for s in slots]
            try:
                with transaction.atomic():
                    for slot, start, end in plan:
                        slot.start, slot.end = start, end
                        slot.save()
            except ValidationError as e:
                form.add_error(None, " ".join(e.messages))
            else:
                _refresh_phase_dates({s.phase_id for s in slots})
                label = new_start.strftime("%d %b")
                schedule_history.record(
                    request.user, ScheduleActionType.MOVE,
                    before, [schedule_history.snapshot(s) for s in slots],
                    summary="Moved schedule to start {}".format(label),
                    forced=bool(overrides),
                    overridden="; ".join(overrides),
                    override_reason=_override_reason(request),
                )
                logger.info(
                    "Schedule moved to %s by %s: %d slots on %s",
                    new_start, request.user, len(slots), phase or job,
                )
                data["form_is_valid"] = True
                data["message"] = (
                    "{} timeslot{} moved to start {}, keeping their spacing in "
                    "working days.".format(
                        len(slots), "" if len(slots) == 1 else "s",
                        new_start.strftime("%d %b %Y"),
                    )
                )
                return JsonResponse(data)
        if form.is_valid() and not form.to_date():
            qs = base
            if form.cleaned_data["only_future"]:
                qs = qs.filter(start__date__gte=timezone.now().date())
            delta = timedelta(days=form.signed_days())
            affected = list(qs.values_list("phase_id", flat=True).distinct())
            affected_pks = list(qs.values_list("pk", flat=True))
            before = [schedule_history.snapshot(s) for s in TimeSlot.objects.filter(pk__in=affected_pks)]
            count = qs.update(start=F("start") + delta, end=F("end") + delta)
            _refresh_phase_dates(affected)
            schedule_history.record(
                request.user, ScheduleActionType.MOVE,
                before, [schedule_history.snapshot(s) for s in TimeSlot.objects.filter(pk__in=affected_pks)],
            )
            n = form.signed_days()
            logger.info(
                "Schedule shifted by %s: %d slots %+d days on %s",
                request.user, count, n, phase or job,
            )
            when = "later" if n > 0 else "earlier"
            data["form_is_valid"] = True
            data["message"] = "{} timeslot{} shifted {} day{} {}.".format(
                count, "" if count == 1 else "s", abs(n),
                "" if abs(n) == 1 else "s", when,
            )
        else:
            data["form_is_valid"] = False
    else:
        form = ScheduleShiftForm()

    context = {"form": form, "job": job, "phase": phase, "locked_notice": notice}
    data["html_form"] = loader.render_to_string(template, context, request=request)
    return JsonResponse(data)


def _handle_swap(request, job, phase, scheduled_users, template):
    data = {}
    base, _, notice = _reschedulable(job, phase, _base_slot_qs(job, phase))
    if request.method == "POST":
        form = ScheduleSwapForm(request.POST, scheduled_users=scheduled_users)
        if form.is_valid() and not base.exists() and notice:
            _refuse_locked(form, notice)
        if form.is_valid():
            a = form.cleaned_data["user_a"]
            b = form.cleaned_data["user_b"]
            a_ids = list(base.filter(user=a).values_list("pk", flat=True))
            b_ids = list(base.filter(user=b).values_list("pk", flat=True))
            all_ids = a_ids + b_ids
            before = [schedule_history.snapshot(s) for s in TimeSlot.objects.filter(pk__in=all_ids)]
            TimeSlot.objects.filter(pk__in=a_ids).update(user=b)
            TimeSlot.objects.filter(pk__in=b_ids).update(user=a)
            schedule_history.record(
                request.user, ScheduleActionType.MOVE,
                before, [schedule_history.snapshot(s) for s in TimeSlot.objects.filter(pk__in=all_ids)],
            )
            logger.info(
                "Schedule swap by %s: %s (%d) <-> %s (%d) on %s",
                request.user, a, len(a_ids), b, len(b_ids), phase or job,
            )
            data["form_is_valid"] = True
            data["message"] = "Swapped {} and {} timeslots between {} and {}.".format(
                len(a_ids), len(b_ids), a.get_full_name(), b.get_full_name()
            )
        else:
            data["form_is_valid"] = False
    else:
        form = ScheduleSwapForm(scheduled_users=scheduled_users)

    context = {"form": form, "job": job, "phase": phase, "locked_notice": notice}
    data["html_form"] = loader.render_to_string(template, context, request=request)
    return JsonResponse(data)


def _handle_onsite(request, job, phase, scheduled_users, template):
    data = {}
    base, _, notice = _reschedulable(job, phase, _base_slot_qs(job, phase).filter(
        deliveryRole=TimeSlotDeliveryRole.DELIVERY
    ))
    if request.method == "POST":
        form = ScheduleOnsiteForm(request.POST, scheduled_users=scheduled_users)
        if form.is_valid() and not base.exists() and notice:
            _refuse_locked(form, notice)
        if form.is_valid():
            onsite = form.cleaned_data["location"] == "onsite"
            qs = base
            target_user = form.cleaned_data.get("user")
            if target_user:
                qs = qs.filter(user=target_user)
            affected_pks = list(qs.values_list("pk", flat=True))
            before = [schedule_history.snapshot(s) for s in TimeSlot.objects.filter(pk__in=affected_pks)]
            count = qs.update(is_onsite=onsite)
            schedule_history.record(
                request.user, ScheduleActionType.UPDATE,
                before, [schedule_history.snapshot(s) for s in TimeSlot.objects.filter(pk__in=affected_pks)],
            )
            logger.info(
                "Schedule onsite=%s by %s: %d slots on %s",
                onsite, request.user, count, phase or job,
            )
            data["form_is_valid"] = True
            data["message"] = "{} delivery timeslot{} set as {}.".format(
                count, "" if count == 1 else "s", "onsite" if onsite else "remote"
            )
        else:
            data["form_is_valid"] = False
    else:
        form = ScheduleOnsiteForm(scheduled_users=scheduled_users)

    context = {"form": form, "job": job, "phase": phase, "locked_notice": notice}
    data["html_form"] = loader.render_to_string(template, context, request=request)
    return JsonResponse(data)


_SHIFT_TMPL = "jobtracker/modals/schedule_shift.html"
_SWAP_TMPL = "jobtracker/modals/schedule_swap.html"
_ONSITE_TMPL = "jobtracker/modals/schedule_onsite.html"


@job_permission_required_or_403("jobtracker.can_schedule_job", (Job, "slug", "slug"))
def shift_job_schedule(request, slug):
    job = get_object_or_404(Job, slug=slug)
    return _handle_shift(request, job, None, _SHIFT_TMPL)


@job_permission_required_or_403("jobtracker.can_schedule_job", (Phase, "slug", "slug"))
def shift_phase_schedule(request, job_slug, slug):
    job = get_object_or_404(Job, slug=job_slug)
    phase = get_object_or_404(Phase, job=job, slug=slug)
    return _handle_shift(request, job, phase, _SHIFT_TMPL)


@job_permission_required_or_403("jobtracker.can_schedule_job", (Job, "slug", "slug"))
def swap_job_schedule(request, slug):
    job = get_object_or_404(Job, slug=slug)
    return _handle_swap(request, job, None, job.team_scheduled(), _SWAP_TMPL)


@job_permission_required_or_403("jobtracker.can_schedule_job", (Phase, "slug", "slug"))
def swap_phase_schedule(request, job_slug, slug):
    job = get_object_or_404(Job, slug=job_slug)
    phase = get_object_or_404(Phase, job=job, slug=slug)
    return _handle_swap(request, job, phase, phase.team_scheduled(), _SWAP_TMPL)


@job_permission_required_or_403("jobtracker.can_schedule_job", (Job, "slug", "slug"))
def onsite_job_schedule(request, slug):
    job = get_object_or_404(Job, slug=slug)
    return _handle_onsite(request, job, None, job.team_scheduled(), _ONSITE_TMPL)


@job_permission_required_or_403("jobtracker.can_schedule_job", (Phase, "slug", "slug"))
def onsite_phase_schedule(request, job_slug, slug):
    job = get_object_or_404(Job, slug=job_slug)
    phase = get_object_or_404(Phase, job=job, slug=slug)
    return _handle_onsite(request, job, phase, phase.team_scheduled(), _ONSITE_TMPL)
