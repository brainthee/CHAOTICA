from decimal import Decimal

from django.urls import reverse
from django.template import loader
from django.utils import timezone
from django.http import (
    HttpResponseForbidden,
    JsonResponse,
    HttpResponse,
    HttpResponseRedirect,
    HttpResponseBadRequest,
)
from ..forms.common import LeaveRequestForm
from dateutil.relativedelta import relativedelta
from ..models import LeaveRequest
from ..models.job_levels import UserJobLevel
from .common import page_defaults
from constance import config
from django.db.models import Q, Exists, OuterRef, Prefetch
from django.contrib.auth.decorators import login_required
from guardian.shortcuts import get_objects_for_user
from django.shortcuts import get_object_or_404
from django.contrib import messages
from django.views.decorators.http import (
    require_http_methods,
    require_safe,
)


@login_required
@require_safe
def view_own_leave(request):
    """The requester's view: balance, who approves, and their requests split
    into awaiting a decision / coming up / history."""
    now = timezone.now()
    leave_list = list(
        # Through the relation so every row shares request.user (and its
        # cached timezone / hours / holidays) instead of a fresh copy each.
        request.user.leave_records.all()
        .select_related("timeslot__rm_inbound__record", "authorised_by", "declined_by")
        .order_by("start_date")
    )
    awaiting = [l for l in leave_list if l.status_key == "awaiting" and l.end_date > now]
    upcoming = [l for l in leave_list if l.status_key == "approved" and l.end_date > now]
    history = sorted(
        (l for l in leave_list if l not in awaiting and l not in upcoming),
        key=lambda l: l.start_date,
        reverse=True,
    )
    managers = request.user.get_active_managers()
    approvers = (
        list(managers)
        if managers
        else list(LeaveRequest(user=request.user).get_fallback_approvers())
    )
    context = {
        "balance": request.user.leave_balance(),
        "awaiting": awaiting,
        "upcoming": upcoming,
        "history": history,
        "approvers": approvers,
        "approver_is_fallback": not managers,
    }
    template = loader.get_template("view_own_leave.html")
    context = {**context, **page_defaults(request)}
    return HttpResponse(template.render(context, request))


@login_required
@require_http_methods(["POST", "GET"])
def request_own_leave(request):
    if request.method == "POST":
        from django.db import transaction
        from ..models import User

        with transaction.atomic():
            # One submission per person at a time: a double-click otherwise
            # passes the overlap check twice and saves two requests.
            User.objects.select_for_update().filter(pk=request.user.pk).first()
            form = LeaveRequestForm(request.POST, request=request)
            leave = None
            if form.is_valid():
                leave = form.save(commit=False)
                leave.user = request.user
                leave.save()
        if leave is not None:
            leave.send_request_notification()
            messages.success(
                request,
                f"Leave requested for {leave.display_range()} ({leave.days} day(s)). "
                "You'll be notified when it's decided.",
            )
            return HttpResponseRedirect(reverse("view_own_leave"))
    else:
        form = LeaveRequestForm(request=request)

    from ..utils.leave import non_working_weekdays, user_holidays

    # Days already covered by the user's own approved / awaiting leave, marked
    # on the picker (ISO date -> "Approved" / "Awaiting approval").
    existing_days = {}
    for other in request.user.leave_records.filter(
        cancelled=False,
        declined=False,
        end_date__gte=timezone.now() - relativedelta(years=1),
        start_date__lte=timezone.now() + relativedelta(years=2),
    ):
        day, last = other.local_start_day, other.local_end_day
        while day <= last:
            existing_days[day.isoformat()] = other.status_label
            day += relativedelta(days=1)

    context = {
        "existing_leave_days": existing_days,
        # JS getDay() numbering (Sun=0) for dimming days off on the picker.
        "non_working_js_days": [(d + 1) % 7 for d in non_working_weekdays(request.user)],
        "form": form,
        "balance": request.user.leave_balance(),
        "assessment": form.assessment,
        # Marked on the date picker.
        "holiday_dates": {d.isoformat(): r for d, r in user_holidays(request.user).items()},
    }
    template = loader.get_template("forms/add_leave_form.html")
    context = {**context, **page_defaults(request)}
    return HttpResponse(template.render(context, request))


@login_required
@require_safe
def request_own_leave_preview(request):
    """Live summary for the request page: runs the same form + checks as the
    real submission, without saving."""
    form = LeaveRequestForm(request.GET, request=request)
    form.is_valid()
    html = loader.render_to_string(
        "partials/leave/request_summary.html",
        {
            "form": form,
            "assessment": form.assessment,
            "balance": request.user.leave_balance(),
        },
        request=request,
    )
    return JsonResponse({"html": html})


@login_required
@require_safe
def manage_leave(request):
    context = {}
    from jobtracker.models import OrganisationalUnit, TimeSlot
    from jobtracker.models.orgunit import OrganisationalUnitMember
    from jobtracker.enums import DefaultTimeSlotTypes

    # Units whose members' leave we can see: view-all or approve (a unit
    # Manager can decide anyone's leave in their unit, so must see it).
    units_with_perm = get_objects_for_user(
        request.user,
        ["jobtracker.can_view_all_leave_requests", "jobtracker.can_approve_leave_requests"],
        OrganisationalUnit,
        any_perm=True,
    )
    approve_units = {
        u.pk: u
        for u in get_objects_for_user(
            request.user, "jobtracker.can_approve_leave_requests", OrganisationalUnit
        )
    }

    # Manager-less people whose requests are routed to us (unit lead, unit
    # Manager or the configured fallback approver); see get_fallback_approvers.
    from ..models.leave import leave_routed_requester_ids

    fallback_q = Q(user_id__in=leave_routed_requester_ids(request.user))

    history_cutoff = timezone.now() - relativedelta(months=config.LEAVE_HISTORY_MONTHS)
    all_leave = list(
        LeaveRequest.objects.filter(
            # Show future leave and past leave within the configured history window
            Q(end_date__gte=timezone.now())
            | Q(start_date__gte=history_cutoff),
        )
        .filter(
            # Current members of units we have permission over (same rule as
            # can_user_view, so View never 403s on a listed request).
            Q(
                user__unit_memberships__unit__in=units_with_perm,
                user__unit_memberships__left_date__isnull=True,
            )
            | Q(user__manager=request.user)  # where we're manager
            | Q(user__acting_manager=request.user)  # where we're acting manager
            | Q(user=request.user)  # and our own of course....
            | fallback_q  # manager-less people whose requests come to us
        )
        .select_related(
            "user",
            "user__manager",
            "user__acting_manager",
            "user__city",
            "user__city__country",
            "user__manager__city",
            "user__manager__city__country",
            "user__acting_manager__city",
            "user__acting_manager__city__country",
            "timeslot__rm_inbound__record",
            "authorised_by",
            "declined_by",
        )
        .prefetch_related(
            Prefetch(
                "user__unit_memberships",
                queryset=OrganisationalUnitMember.objects.select_related("unit"),
            ),
            Prefetch(
                "user__job_level_history",
                queryset=UserJobLevel.objects.filter(is_current=True).select_related(
                    "job_level"
                ),
                to_attr="_current_levels",
            ),
            Prefetch(
                "user__manager__job_level_history",
                queryset=UserJobLevel.objects.filter(is_current=True).select_related(
                    "job_level"
                ),
                to_attr="_current_levels",
            ),
            Prefetch(
                "user__acting_manager__job_level_history",
                queryset=UserJobLevel.objects.filter(is_current=True).select_related(
                    "job_level"
                ),
                to_attr="_current_levels",
            ),
        )
        .annotate(
            has_overlapping_work=Exists(
                TimeSlot.objects.filter(
                    user=OuterRef("user"),
                    slot_type=DefaultTimeSlotTypes.DELIVERY,
                    start__lte=OuterRef("end_date"),
                    end__gte=OuterRef("start_date"),
                )
            )
        )
        .distinct()
    )

    from ..utils.leave import prime_holidays

    prime_holidays([l.user for l in all_leave])

    now = timezone.now()
    awaiting = [
        l for l in all_leave if l.status_key == "awaiting" and l.end_date > now
    ]
    me = request.user

    def can_decide(l):
        # can_user_auth, answered from what's already loaded (it otherwise
        # costs several queries per row); the rare fallback case asks it.
        if l.cancelled or l.user_id == me.pk:
            return False
        if me.pk in (l.user.manager_id, l.user.acting_manager_id) and me in l.user.get_active_managers():
            return True
        if any(m.left_date is None and m.unit_id in approve_units for m in l.user.unit_memberships.all()):
            return True
        return not l.user.get_active_managers() and l.can_user_auth(me)

    for l in awaiting:
        l.user_can_decide = can_decide(l)
        l.is_direct_report = request.user.pk in (
            l.user.manager_id,
            l.user.acting_manager_id,
        )
    # Mine to decide: direct reports, then others in units where I approve
    # leave (e.g. as the unit's Manager), soonest first.
    to_decide = sorted(
        (l for l in awaiting if l.user_can_decide and l.user_id != request.user.pk),
        key=lambda l: (not l.is_direct_report, l.start_date),
    )
    for l in to_decide:
        _attach_review_context(l, request.user)
        if not l.is_direct_report:
            # Which of their units gives me the say (for "why am I seeing this").
            l.decide_via_units = [
                m.unit for m in l.user.unit_memberships.all()
                if m.left_date is None and m.unit_id in approve_units
            ]
    decide_reports = [l for l in to_decide if l.is_direct_report]
    decide_units = [l for l in to_decide if not l.is_direct_report]
    others_awaiting = [l for l in awaiting if l not in to_decide]

    horizon = now + relativedelta(weeks=4)
    off_soon = sorted(
        (
            l
            for l in all_leave
            if l.status_key == "approved" and l.end_date > now and l.start_date < horizon
        ),
        key=lambda l: l.start_date,
    )
    # Everything in scope, awaiting included (they're also listed above).
    history = sorted(all_leave, key=lambda l: l.start_date, reverse=True)

    context = {
        "to_decide": to_decide,
        "decide_reports": decide_reports,
        "decide_units": decide_units,
        "others_awaiting": others_awaiting,
        "off_soon": off_soon,
        "history": history,
        "history_months": config.LEAVE_HISTORY_MONTHS,
    }
    template = loader.get_template("manage_leave.html")
    context = {**context, **page_defaults(request)}
    return HttpResponse(template.render(context, request))


def _attach_review_context(leave, viewer):
    """What an approver needs to decide: the requester's balance after this
    request, clashing scheduled work and who else is off."""
    from ..utils.leave import leave_balance, user_tz

    balance = leave_balance(leave.user, on=leave.start_date.astimezone(user_tz(leave.user)).date())
    leave.review_balance = balance
    # ``available`` already deducts this request if it's awaiting or approved;
    # a declined one being reconsidered isn't in it yet.
    leave.review_available_after = (
        balance.available - Decimal(str(leave.days))
        if leave.status_key == "declined"
        else balance.available
    )
    leave.review_work = list(leave.overlapping_work_slots())
    leave.review_team_off = list(leave.overlapping_team_leave(viewer)[:8])
    return leave


@login_required
@require_http_methods(["GET", "POST"])
def manage_leave_auth_request(request, pk):
    """Review a request: GET renders the review modal; POST approves
    (``user_action=approve_action``) or declines (``reject_action``, with an
    optional ``reason``)."""
    leave = get_object_or_404(
        LeaveRequest.objects.select_related("user", "authorised_by", "declined_by"), pk=pk
    )
    can_decide = leave.can_user_auth(request.user)
    if not (can_decide or leave.can_user_view(request.user)):
        return HttpResponseForbidden()

    data = dict()
    if request.method == "POST":
        if not can_decide:
            return HttpResponseForbidden()
        action = request.POST.get("user_action")
        inline = request.POST.get("inline") == "1"  # Manage Leave's cards
        if action == "approve_action" and (request.POST.get("reason") or "").strip():
            # A decline reason with Approve would be silently dropped.
            done, verb = False, "approved"
            leave.decide_error = "A reason is only used when declining. Clear it to approve."
        elif action == "approve_action":
            done = leave.authorise(request.user)
            verb = "approved"
        elif action == "reject_action":
            done = leave.decline(request.user, reason=request.POST.get("reason", ""))
            verb = "declined"
        else:
            return HttpResponseBadRequest()
        data["form_is_valid"] = bool(done)
        data["message"] = (
            f"{leave.user}'s leave ({leave.display_range()}) {verb}."
            if done
            else leave.decide_error
        )
        if inline:
            # The cards only need the outcome, not a re-rendered modal.
            return JsonResponse(data)
        if done:
            # The modal closes and the page reloads: say what happened.
            messages.success(request, data["message"])

    _attach_review_context(leave, request.user)
    data["html_form"] = loader.render_to_string(
        "modals/leave_auth.html",
        {
            "leave": leave,
            "can_decide": can_decide,
            # Why a decision just failed, shown in the re-rendered modal.
            "decide_error": data.get("message") if data.get("form_is_valid") is False else "",
            # Job names only for people who'd see them anyway.
            "show_work_names": can_decide or request.user in leave.user.get_active_managers(),
        },
        request=request,
    )
    return JsonResponse(data)


@login_required
@require_http_methods(["GET", "POST"])
def cancel_own_leave(request, pk):
    leave = get_object_or_404(LeaveRequest, pk=pk, user=request.user)

    # Okay, lets go!
    data = dict()
    if request.method == "POST":
        # First, check we're allowed to process this...
        if not leave.can_cancel():
            return HttpResponseForbidden()

        # We need to check which button was pressed... accept or reject!
        if request.POST.get("user_action") == "approve_action":
            data["form_is_valid"] = bool(leave.cancel())
        else:
            # invalid choice...
            return HttpResponseBadRequest()

    context = {
        "leave": leave,
    }
    data["html_form"] = loader.render_to_string(
        "modals/leave_cancel.html", context, request=request
    )
    return JsonResponse(data)
