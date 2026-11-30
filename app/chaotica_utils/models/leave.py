from django.db import models, transaction
from ..enums import LeaveRequestTypes
from notifications.enums import NotificationTypes
from django.conf import settings
from django.urls import reverse
from django.utils import timezone
from datetime import timedelta
from notifications.utils import send_notifications
from jobtracker.enums import DefaultTimeSlotTypes
from business_duration import businessDuration
from constance import config
from ..utils import get_sentinel_user
import pytz


def _leave_working_hours(user):
    from ..utils.leave import working_hours

    return working_hours(user)


def leave_visible_unit_ids(viewer):
    """Units whose members' leave ``viewer`` may see (view-all or approve),
    cached on the instance."""
    if not hasattr(viewer, "_leave_visible_units"):
        from guardian.shortcuts import get_objects_for_user
        from jobtracker.models import OrganisationalUnit

        viewer._leave_visible_units = set(
            get_objects_for_user(
                viewer,
                ["jobtracker.can_view_all_leave_requests", "jobtracker.can_approve_leave_requests"],
                OrganisationalUnit,
                any_perm=True,
            ).values_list("pk", flat=True)
        )
    return viewer._leave_visible_units


def fallback_approver_email():
    """LEAVE_FALLBACK_APPROVER, normalised ('' when unset)."""
    return (config.LEAVE_FALLBACK_APPROVER or "").strip().lower()


def no_active_manager_q(prefix=""):
    """Q for users with no active manager or acting manager (as
    User.get_active_managers: unset, deactivated, or themselves)."""
    f = lambda name: f"{prefix}{name}"  # noqa: E731
    return (
        models.Q(**{f("manager__isnull"): True})
        | models.Q(**{f("manager__is_active"): False})
        | models.Q(**{f("manager"): models.F(f("pk") if prefix == "" else prefix.rstrip("_") + "__pk")})
    ) & (
        models.Q(**{f("acting_manager__isnull"): True})
        | models.Q(**{f("acting_manager__is_active"): False})
        | models.Q(**{f("acting_manager"): models.F(f("pk") if prefix == "" else prefix.rstrip("_") + "__pk")})
    )


def leave_routed_requester_ids(viewer):
    """Users with no active manager whose leave requests are routed to
    ``viewer`` by get_fallback_approvers (as a unit lead, unit Manager or
    the configured fallback approver). Cached on the instance."""
    if hasattr(viewer, "_leave_routed_cache"):
        return viewer._leave_routed_cache
    from ..models import User
    from jobtracker.models.orgunit import OrganisationalUnitMember

    candidates = User.objects.filter(is_active=True).filter(no_active_manager_q()).exclude(pk=viewer.pk)
    email = (viewer.email or "").strip().lower()
    if not (email and email == fallback_approver_email()):
        # Otherwise only people in units the viewer leads or manages.
        my_units = set(
            OrganisationalUnitMember.objects.filter(
                member=viewer, left_date__isnull=True
            ).filter(models.Q(roles__manage_role=True) | models.Q(unit__leads=viewer)).values_list("unit_id", flat=True)
        )
        if not my_units:
            viewer._leave_routed_cache = set()
            return viewer._leave_routed_cache
        candidates = candidates.filter(
            unit_memberships__unit_id__in=my_units, unit_memberships__left_date__isnull=True
        ).distinct()
    viewer._leave_routed_cache = {
        u.pk
        for u in candidates
        if LeaveRequest(user=u).get_fallback_approvers().filter(pk=viewer.pk).exists()
    }
    return viewer._leave_routed_cache


class LeaveRequest(models.Model):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="leave_records",
    )

    requested_on = models.DateTimeField(auto_now_add=True)
    start_date = models.DateTimeField(db_index=True)
    end_date = models.DateTimeField(db_index=True)

    type_of_leave = models.IntegerField(choices=LeaveRequestTypes.CHOICES)
    notes = models.TextField(blank=True)

    authorised = models.BooleanField(default=False)
    authorised_on = models.DateTimeField(null=True, blank=True)
    authorised_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        related_name="leave_records_authorised",
        null=True,
        blank=True,
        on_delete=models.SET(get_sentinel_user),
    )

    timeslot = models.ForeignKey(
        "jobtracker.TimeSlot",
        related_name="leaverequest",
        null=True,
        blank=True,
        on_delete=models.CASCADE,
    )

    cancelled = models.BooleanField(default=False)
    cancelled_on = models.DateTimeField(null=True, blank=True)

    declined = models.BooleanField(default=False)
    declined_on = models.DateTimeField(null=True, blank=True)
    declined_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        related_name="leave_records_declined",
        null=True,
        blank=True,
        on_delete=models.SET(get_sentinel_user),
    )
    decline_reason = models.TextField(
        blank=True, help_text="Why the request was declined (shown to the requester)"
    )

    class Meta:
        verbose_name = "Leave Request"
        ordering = ["-start_date"]

    # ---- Display helpers -------------------------------------------------

    @property
    def status_key(self):
        """One of cancelled / declined / approved / awaiting."""
        if self.cancelled:
            return "cancelled"
        if self.declined:
            return "declined"
        if self.authorised:
            return "approved"
        return "awaiting"

    @property
    def status_label(self):
        return {
            "cancelled": "Cancelled",
            "declined": "Declined",
            "approved": "Approved",
            "awaiting": "Awaiting approval",
        }[self.status_key]

    @property
    def status_colour(self):
        return {
            "cancelled": "secondary",
            "declined": "danger",
            "approved": "success",
            "awaiting": "warning",
        }[self.status_key]

    def _local(self, dt):
        from ..utils.leave import user_tz

        return dt.astimezone(user_tz(self.user))

    def _midday(self):
        wh = _leave_working_hours(self.user)
        start = wh["start"].hour * 60 + wh["start"].minute
        end = wh["end"].hour * 60 + wh["end"].minute
        return (start + end) / 2

    def _working_minutes(self):
        wh = _leave_working_hours(self.user)
        return wh["start"].hour * 60 + wh["start"].minute, wh["end"].hour * 60 + wh["end"].minute

    def starts_half_day(self):
        """Starts in the afternoon (a PM half day on the first day). Only
        within the working day, so e.g. an evening start isn't 'afternoon'."""
        t = self._local(self.start_date)
        _, day_end = self._working_minutes()
        return self._midday() - 1 <= t.hour * 60 + t.minute < day_end

    def ends_half_day(self):
        """Ends at lunchtime (an AM half day on the last day). Only within
        the working day, so leave ending at midnight isn't 'morning'."""
        t = self._local(self.end_date)
        day_start, _ = self._working_minutes()
        return day_start < t.hour * 60 + t.minute <= self._midday() + 1

    @property
    def local_start_day(self):
        return self._local(self.start_date).date()

    @property
    def local_end_day(self):
        """Last day off. Leave ending before the working day starts (e.g. at
        midnight, as older records do) ends on the previous day."""
        end = self._local(self.end_date)
        day_start, _ = self._working_minutes()
        if end.hour * 60 + end.minute <= day_start and end.date() > self.local_start_day:
            return end.date() - timedelta(days=1)
        return end.date()

    def display_range(self):
        """e.g. "Mon 7 Dec – Fri 11 Dec 2026", "Mon 7 Dec 2026 (afternoon)"."""
        start, end = self.local_start_day, self.local_end_day
        pm = " (afternoon)" if self.starts_half_day() else ""
        am = " (morning)" if self.ends_half_day() else ""
        if start == end:
            part = " (afternoon)" if pm else (" (morning)" if am else "")
            return f"{start:%a} {start.day} {start:%b %Y}{part}"
        first = f"{start:%a} {start.day} {start:%b}" + ("" if start.year == end.year else f" {start:%Y}")
        return f"{first}{pm} – {end:%a} {end.day} {end:%b %Y}{am}"

    @property
    def days(self):
        """Working days covered (memoised)."""
        if not hasattr(self, "_days_cache"):
            self._days_cache = self.affected_days()
        return self._days_cache

    @property
    def manager_names(self):
        """The requester's active manager / acting manager, for display."""
        return ", ".join(m.get_full_name() or m.email for m in self.user.get_active_managers())

    @property
    def can_reapprove(self):
        """A declined request can be approved instead until it starts."""
        return self.declined and not self.cancelled and self.start_date > timezone.now()

    def is_past(self):
        return self.end_date <= timezone.now()

    def in_progress(self):
        return self.start_date <= timezone.now() < self.end_date

    def overlapping_work_slots(self):
        """Delivery slots this leave clashes with (for reviewers)."""
        from jobtracker.enums import PhaseStatuses

        return (
            self.user.timeslots.filter(
                slot_type=DefaultTimeSlotTypes.DELIVERY,
                start__lt=self.end_date,
                end__gt=self.start_date,
            )
            .exclude(phase__status__in=PhaseStatuses.IGNORED_STATUSES)
            .select_related("phase", "phase__job")
            .order_by("start")
        )

    def overlapping_team_leave(self, viewer=None):
        """Approved / awaiting leave overlapping these dates of people in the
        requester's current units, or sharing their manager — "who else is
        off". With ``viewer``, only what they may see: colleagues in units
        where they can view or approve leave, plus their own reports."""
        from jobtracker.models.orgunit import OrganisationalUnitMember

        # From the (usually prefetched) memberships rather than a new query.
        unit_ids = {m.unit_id for m in self.user.unit_memberships.all() if m.left_date is None}
        managers = [m.pk for m in self.user.get_active_managers()]
        if viewer is not None and not viewer.is_superuser:
            unit_ids &= leave_visible_unit_ids(viewer)
            managers = [pk for pk in managers if pk == viewer.pk]
        colleagues = OrganisationalUnitMember.objects.filter(
            unit_id__in=unit_ids, left_date__isnull=True
        ).values("member_id")
        q = models.Q(user_id__in=colleagues)
        if managers:
            q |= models.Q(user__manager_id__in=managers) | models.Q(
                user__acting_manager_id__in=managers
            )
        return (
            LeaveRequest.objects.filter(q)
            .filter(
                cancelled=False,
                declined=False,
                start_date__lt=self.end_date,
                end_date__gt=self.start_date,
            )
            .exclude(user=self.user)
            .select_related("user")
            # Their dates are shown in their own unit's timezone.
            .prefetch_related("user__unit_memberships__unit")
            .distinct()
            .order_by("start_date")
        )

    def overlaps_work(self):
        return self.user.timeslots.filter(
            slot_type=DefaultTimeSlotTypes.DELIVERY,
            start__lte=self.end_date,
            end__gte=self.start_date,
        ).exists()

    def overlaps_confirmed_work(self):
        from jobtracker.enums import PhaseStatuses

        return (
            self.user.timeslots.filter(
                slot_type=DefaultTimeSlotTypes.DELIVERY,
                phase__status__gte=PhaseStatuses.SCHEDULED_CONFIRMED,
                start__lte=self.end_date,
                end__gte=self.start_date,
            )
            # Cancelled/postponed/deleted phases are >= SCHEDULED_CONFIRMED too;
            # a leave request overlapping one of those is not overlapping real
            # confirmed work.
            .exclude(phase__status__in=PhaseStatuses.IGNORED_STATUSES)
            .exists()
        )

    def requested_late(self):
        return self.start_date < (
            self.requested_on + timedelta(days=config.LEAVE_DAYS_NOTICE)
        )

    def affected_days(self, start=None, end=None):
        """Working days this leave covers, skipping weekends and the user's
        public holidays (``utils.leave.user_holidays``). ``start`` / ``end`` (aware datetimes)
        clip it to a window, so leave in progress or spanning a leave-year
        boundary counts only its share of each side."""
        unit = "hour"
        days = 0
        clip_start = max(self.start_date, start) if start else self.start_date
        clip_end = min(self.end_date, end) if end else self.end_date
        if clip_end <= clip_start:
            return 0
        working_hours = _leave_working_hours(self.user)

        from ..utils.leave import non_working_weekdays, user_holidays, user_tz

        local_tz = user_tz(self.user)

        # Convert UTC datetimes to local time so wall-clock times match
        # the business hour boundaries (which are defined in local time)
        local_start = clip_start.astimezone(local_tz)
        local_end = clip_end.astimezone(local_tz)

        hours = businessDuration(
            local_start,
            local_end,
            unit=unit,
            starttime=working_hours["start"],
            endtime=working_hours["end"],
            holidaylist=list(user_holidays(self.user)),
            weekendlist=non_working_weekdays(self.user),
        )
        # Calculate hours in a working day from clock times (DST-independent)
        hours_in_working_day = (
            working_hours["end"].hour * 60
            + working_hours["end"].minute
            - working_hours["start"].hour * 60
            - working_hours["start"].minute
        ) / 60.0
        if hours:
            days = hours / hours_in_working_day
        return round(days, 2)

    @property
    def rm_managed(self):
        """Imported from Resource Manager, which owns it: change it in RM."""
        return bool(self.timeslot_id) and self.timeslot.rm_managed

    def can_cancel(self):
        # Can't cancel past or already-cancelled leave, or leave RM owns.
        if self.rm_managed:
            return False
        if self.start_date < timezone.now():
            return False
        if self.cancelled:
            return False
        if self.declined:
            # Nothing to withdraw: it was already turned down.
            return False
        return True

    def get_fallback_approvers(self):
        """Who gets a request when the requester has no active manager — a
        small, deliberate group rather than everyone who *can* approve:

        1. the lead(s) of the requester's current unit(s); else
        2. members holding the unit management role ("Manager") there; else
        3. the person named in the LEAVE_FALLBACK_APPROVER setting.

        Never the requester. (Anyone with ``can_approve_leave_requests`` in the
        unit can still approve it from Manage Leave; they just aren't pinged.)
        """
        from ..models import User
        from jobtracker.models.orgunit import OrganisationalUnitMember

        unit_ids = list(
            self.user.unit_memberships.filter(left_date__isnull=True).values_list(
                "unit_id", flat=True
            )
        )
        people = User.objects.filter(is_active=True).exclude(pk=self.user.pk)
        if unit_ids:
            # Leads who are still members of the unit they lead.
            lead_q = models.Q(pk__in=[])
            for unit_id in unit_ids:
                lead_q |= models.Q(
                    pk__in=OrganisationalUnitMember.objects.filter(
                        unit_id=unit_id, left_date__isnull=True, unit__leads=models.F("member")
                    ).values("member_id")
                )
            leads = people.filter(lead_q).distinct()
            if leads.exists():
                return leads
            managers = people.filter(
                pk__in=OrganisationalUnitMember.objects.filter(
                    unit_id__in=unit_ids,
                    left_date__isnull=True,
                    roles__manage_role=True,
                ).values("member_id")
            )
            if managers.exists():
                return managers
        email = fallback_approver_email()
        if email:
            # Lower() rather than iexact: prod's binary collation makes
            # iexact case-sensitive.
            from django.db.models.functions import Lower, Trim

            return people.annotate(_email=Lower(Trim("email"))).filter(_email=email)
        return User.objects.none()

    def get_approvers(self):
        """Who this request goes to: the requester's active manager and
        acting manager, or :meth:`get_fallback_approvers` when neither is active."""
        from ..models import User

        managers = self.user.get_active_managers()
        if managers:
            return User.objects.filter(pk__in=[m.pk for m in managers])
        return self.get_fallback_approvers()

    def can_user_view(self, user):
        """May see the request's details: the requester, anyone who can
        decide it, or anyone who can view all leave in one of the requester's
        current units (the same people Manage Leave lists it for)."""
        if user == self.user or user in self.user.get_active_managers() or self.can_user_auth(user):
            return True
        # View or approve rights in a current unit (approvers keep access to
        # cancelled requests, which can_user_auth refuses).
        current_units = set(
            self.user.unit_memberships.filter(left_date__isnull=True).values_list("unit_id", flat=True)
        )
        if user.is_superuser or current_units & leave_visible_unit_ids(user):
            return True
        # Whoever a manager-less request was routed to.
        if not self.user.get_active_managers():
            return self.get_fallback_approvers().filter(pk=user.pk).exists()
        return False

    def can_user_auth(self, user):
        if self.cancelled:
            return False
        if user == self.user:
            # Nobody approves their own leave, with or without a manager.
            return False
        if user in self.user.get_active_managers():
            return True
        for membership in self.user.unit_memberships.filter(left_date__isnull=True):
            # Check if user has permission in any of the requester's current units...
            if user.has_perm("can_approve_leave_requests", membership.unit):
                return True
        # With no active manager, whoever the request was routed to can decide
        # it (a unit lead, unit Manager or the configured fallback approver).
        if not self.user.get_active_managers():
            return self.get_fallback_approvers().filter(pk=user.pk).exists()
        return False

    def send_request_notification(self):
        from notifications.utils import AppNotification

        notification = AppNotification(
            notification_type=NotificationTypes.LEAVE_SUBMITTED,
            title=f"Leave Requested - {self.user}",
            message=f"{self.user} has requested leave: {self.display_range()} ({self.days} day(s)).",
            email_template="emails/leave_requested.html",
            link=reverse("manage_leave"),
            entity_type=self.__class__.__name__,
            entity_id=self.pk,
            metadata={},
        )
        send_notifications(notification)

    def send_approved_notification(self):
        from notifications.utils import AppNotification

        notification = AppNotification(
            notification_type=NotificationTypes.LEAVE_APPROVED,
            title="Leave Approved",
            message=f"{self.user}'s leave ({self.display_range()}) has been approved.",
            email_template="emails/leave_approved.html",
            link=reverse("view_own_leave"),
            entity_type=self.__class__.__name__,
            entity_id=self.pk,
            metadata={},
        )
        send_notifications(notification)

    def send_declined_notification(self):
        from notifications.utils import AppNotification

        notification = AppNotification(
            notification_type=NotificationTypes.LEAVE_REJECTED,
            title="Leave Declined",
            # Everyone subscribed to "leave declined" sees this message, so the
            # reason isn't in it: the requester sees it on My Leave and in their
            # email (emails/leave_declined.html shows it to them only).
            message=f"{self.user}'s leave ({self.display_range()}) has been declined by {self.declined_by}.",
            email_template="emails/leave_declined.html",
            link=reverse("view_own_leave"),
            entity_type=self.__class__.__name__,
            entity_id=self.pk,
            metadata={},
        )
        send_notifications(notification)

    def send_cancelled_notification(self):
        from notifications.utils import AppNotification

        notification = AppNotification(
            notification_type=NotificationTypes.LEAVE_CANCELLED,
            title="Leave Cancelled",
            message=f"{self.user}'s leave ({self.display_range()}) has been cancelled.",
            email_template="emails/leave_cancelled.html",
            link=reverse("view_own_leave"),
            entity_type=self.__class__.__name__,
            entity_id=self.pk,
            metadata={},
        )

        send_notifications(notification)

    def _lock(self):
        """Inside a transaction: lock this row and reload it, so concurrent
        deciders act on the current state rather than a stale copy."""
        LeaveRequest.objects.select_for_update().filter(pk=self.pk).first()
        self.refresh_from_db()

    def authorise(self, approved_by):
        """Approve (or approve a declined request instead). Returns True if
        it changed; otherwise False with ``decide_error`` saying why."""
        from jobtracker.models.timeslot import TimeSlot, TimeSlotType

        self.decide_error = "This request has already been decided or cancelled, so nothing changed."
        with transaction.atomic():
            self._lock()
            if self.cancelled or self.authorised:
                return False
            was_declined = self.declined
            if was_declined:
                # Reconsidering: things may have changed since it was declined
                # (e.g. the dates were requested again and approved).
                from ..utils.leave import assess_request

                if self.start_date <= timezone.now():
                    self.decide_error = "This leave has already started, so it can't be approved now."
                    return False
                problems = assess_request(
                    self.user, self.start_date, self.end_date, self.type_of_leave, exclude_pk=self.pk
                ).errors
                if problems:
                    self.decide_error = "Can't approve it now: " + " ".join(problems)
                    return False
            self.declined = False
            self.declined_on = None
            self.declined_by = None
            self.decline_reason = ""
            self.authorised = True
            self.authorised_by = approved_by
            self.authorised_on = timezone.now()
            # Always a slot of its own: a shared one would be deleted (and,
            # via the FK cascade, take other requests with it) on cancel.
            self.timeslot = TimeSlot.objects.create(
                user=self.user,
                start=self.start_date,
                end=self.end_date,
                slot_type=TimeSlotType.get_builtin_object(DefaultTimeSlotTypes.LEAVE),
            )
            self.save()
        self.decide_error = ""
        from ..audit import record_audit
        from ..models import AuditVerb, AuditCategory

        record_audit(
            self,
            AuditVerb.STATUS_CHANGE,
            message=f"Leave request approved for {self.user}",
            actor=approved_by,
            category=AuditCategory.WORKFLOW,
            changes={"authorised": [False, True], **({"declined": [True, False]} if was_declined else {})},
        )
        self.send_approved_notification()
        return True

    def decline(self, declined_by, reason=""):
        self.decide_error = "This request has already been decided or cancelled, so nothing changed."
        with transaction.atomic():
            self._lock()
            if self.authorised or self.cancelled or self.declined:
                return False
            self.declined = True
            self.declined_by = declined_by
            self.declined_on = timezone.now()
            self.decline_reason = (reason or "").strip()
            self.save()
        self.decide_error = ""
        from ..audit import record_audit
        from ..models import AuditVerb, AuditCategory

        record_audit(
            self,
            AuditVerb.STATUS_CHANGE,
            message=f"Leave request declined for {self.user}",
            actor=declined_by,
            category=AuditCategory.WORKFLOW,
            changes={"declined": [False, True]},
        )
        self.send_declined_notification()
        return True

    def cancel(self):
        from jobtracker.models.timeslot import TimeSlot, TimeSlotType

        with transaction.atomic():
            self._lock()
            # State re-check under the lock (timing and RM rules are the
            # caller's: the view checks can_cancel; admin tidy-ups may not).
            if self.cancelled or self.declined:
                return False
            # Set our important fields
            self.cancelled = True
            self.cancelled_on = timezone.now()
            self.authorised = False
            self.declined = False
            # Detach the schedule slot before deleting it: the FK cascades,
            # so deleting it while still linked would delete this request too.
            slot = self.timeslot
            self.timeslot = None
            self.save()
            # Older approvals could share one slot (get_or_create); keep it
            # while another request still uses it, or the cascade deletes that.
            if slot is not None and not LeaveRequest.objects.filter(timeslot=slot).exists():
                slot.delete()
        from ..audit import record_audit
        from ..models import AuditVerb, AuditCategory

        record_audit(
            self,
            AuditVerb.STATUS_CHANGE,
            message=f"Leave request cancelled for {self.user}",
            category=AuditCategory.WORKFLOW,
            changes={"cancelled": [False, True]},
        )
        self.send_cancelled_notification()
        return True
