from django.db import models
from django.urls import reverse
from ..enums import (
    TimeSlotDeliveryRole,
    PhaseStatuses,
    AvailabilityType,
    DefaultTimeSlotTypes,
)
from ..models import Phase, Project
from django.conf import settings
from constance import config
from django.contrib.contenttypes.fields import GenericRelation
from chaotica_utils.models import Note, UserCost
from chaotica_utils.utils import ext_reverse
from chaotica_utils.views.common import log_system_activity
from rm_sync.enums import RMSyncDirection

#: Shown wherever CHAOTICA refuses to change a slot Resource Manager owns.
RM_MANAGED_MESSAGE = "Managed in RM — change it there."
PENDING_SIGNOFF_MESSAGE = (
    "Waiting for scope sign-off: this phase is still Draft. You can move or "
    "resize these bookings; new ones can be added once the scope is signed off."
)
from chaotica_utils.middleware.common import get_current_user
from django.core.exceptions import ValidationError
from django.utils import timezone as dj_timezone
from business_duration import businessDuration
from decimal import Decimal
import zoneinfo
from simple_history.models import HistoricalRecords
from django.db.models.functions import Lower
from contextlib import contextmanager
import contextvars

# Phase ids whose stored dates still need refreshing, while a
# deferred_phase_dates() block is open (None outside one).
_deferred_phase_ids = contextvars.ContextVar("deferred_phase_dates", default=None)


@contextmanager
def deferred_phase_dates():
    """Hold back phase date refreshes while many slots change.

    Each slot save or delete normally refreshes its phase's dates (a save
    re-saves the whole phase). In this block they only note the phase, and
    each noted phase has its dates refreshed once when the block ends without
    an error. A nested block joins the outer one."""
    if _deferred_phase_ids.get() is not None:
        yield
        return
    pending = set()
    token = _deferred_phase_ids.set(pending)
    try:
        yield
    finally:
        _deferred_phase_ids.reset(token)
    for phase in Phase.objects.filter(pk__in=pending):
        phase.refresh_stored_dates()


def _defer_phase_dates(phase_id):
    """Note ``phase_id`` for refreshing later; False if not deferring."""
    pending = _deferred_phase_ids.get()
    if pending is None:
        return False
    pending.add(phase_id)
    return True


class TimeSlotType(models.Model):
    name = models.CharField(max_length=255, unique=True, verbose_name="Name")
    built_in = models.BooleanField(verbose_name="Type is a default type", default=False)
    is_delivery = models.BooleanField(verbose_name="Is a delivery type", default=False)
    is_working = models.BooleanField(verbose_name="Is Working", default=False)
    is_assignable = models.BooleanField(verbose_name="Is Assignable", default=True)
    availability = models.IntegerField(
        verbose_name="Availability",
        help_text="If resource is available or not",
        choices=AvailabilityType.CHOICES,
        default=AvailabilityType.AVAILABLE,
    )

    def __str__(self):
        return "{} - ({})".format(self.name, self.get_availability_display())

    class Meta:
        verbose_name_plural = "Timeslot Types"
        ordering = [Lower("name")]

    @classmethod
    def get_builtin_object(cls, object_pk=DefaultTimeSlotTypes.UNASSIGNED):
        return TimeSlotType.objects.get(pk=object_pk)

    @classmethod
    def get_default_slot_type(cls):
        return DefaultTimeSlotTypes.UNASSIGNED


class TimeSlotComment(models.Model):
    start = models.DateTimeField()
    end = models.DateTimeField()
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        limit_choices_to=(models.Q(is_active=True)),
        related_name="timeslot_comments",
        on_delete=models.CASCADE,
    )
    comment = models.TextField(default="")
    # D15: who wrote it, and the unit whose scheduling rights it was written
    # under (its visibility follows that unit's silo). Null on older comments.
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        related_name="authored_timeslot_comments",
        on_delete=models.SET_NULL,
    )
    unit = models.ForeignKey(
        "jobtracker.OrganisationalUnit",
        null=True,
        blank=True,
        related_name="timeslot_comments",
        on_delete=models.SET_NULL,
    )

    def get_schedule_slot_text_colour(self, bg_colour=None):
        if not bg_colour:
            bg_colour = config.SCHEDULE_COLOR_COMMENT
        color = bg_colour[1:]

        hex_red = int(color[0:2], base=16)
        hex_green = int(color[2:4], base=16)
        hex_blue = int(color[4:6], base=16)

        luminance = hex_red * 0.2126 + hex_green * 0.7152 + hex_blue * 0.0722
        if luminance < 140:
            return "white"
        else:
            return "black"

    def get_schedule_json(self, schedule_colours=None):
        if not schedule_colours:
            schedule_colours = {
                "SCHEDULE_COLOR_COMMENT": config.SCHEDULE_COLOR_COMMENT,
            }

        data = {
            "id": self.pk,
            "title": self.comment,
            "resourceId": self.user.pk,
            "start": self.start,
            "can_edit": True,  # Fix this
            "edit_url": reverse(
                "change_scheduler_slot_comment",
                kwargs={"pk": self.pk},
            ),
            "display": "block",
            "end": self.end,
            "userId": self.user.pk,
            "icon": "far fa-comment-dots",
            "color": schedule_colours["SCHEDULE_COLOR_COMMENT"],
            "textColor": self.get_schedule_slot_text_colour(
                schedule_colours["SCHEDULE_COLOR_COMMENT"]
            ),
            "classNames": "p-1 rounded-3",
            "is_comment": True,
        }
        return data

    def __str__(self):
        return "{}-{} {}".format(self.start, self.end, self.comment)


class TimeSlot(models.Model):
    start = models.DateTimeField()
    end = models.DateTimeField()
    updated = models.DateTimeField(auto_now=True)
    notes = GenericRelation(Note)
    history = HistoricalRecords()
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        limit_choices_to=(models.Q(is_active=True)),
        related_name="timeslots",
        on_delete=models.CASCADE,
    )

    slot_type = models.ForeignKey(
        TimeSlotType,
        related_name="timeslots",
        on_delete=models.CASCADE,
        default=TimeSlotType.get_default_slot_type,
    )

    phase = models.ForeignKey(
        Phase, related_name="timeslots", null=True, blank=True, on_delete=models.CASCADE
    )

    project = models.ForeignKey(
        Project,
        related_name="timeslots",
        null=True,
        blank=True,
        on_delete=models.CASCADE,
    )

    deliveryRole = models.IntegerField(
        verbose_name="Delivery Type",
        help_text="Type of role in job",
        choices=TimeSlotDeliveryRole.CHOICES,
        default=TimeSlotDeliveryRole.NA,
    )
    is_onsite = models.BooleanField(
        verbose_name="Is onsite", help_text="Is this slot onsite", default=False
    )

    @property
    def phase_or_none(self):
        """The related Phase, or None when phase_id is dangling.

        Accessing ``self.phase`` raises ``Phase.DoesNotExist`` if phase_id
        points at a row that was hard-deleted outside Django's CASCADE (orphaned
        delivery slot). That 500s anything that renders the slot — the profile
        page, the scheduler, etc. (Sentry CHAOTICA-12Q). Read the phase through
        this everywhere we only need to display/inspect it.
        """
        try:
            return self.phase
        except Phase.DoesNotExist:
            return None

    @property
    def slug(self):
        if self.is_delivery():
            phase = self.phase_or_none
            return phase.job.slug if phase else None
        elif self.is_project():
            return None
        return None

    def is_valid(self):
        if self.is_delivery() and self.phase_or_none:
            return True
        elif self.is_project() and self.project:
            return True
        elif self.is_internal() and not self.phase_or_none and not self.project:
            return True
        return False

    def is_delivery(self):
        return self.slot_type_id == DefaultTimeSlotTypes.DELIVERY

    def is_project(self):
        return self.slot_type_id == DefaultTimeSlotTypes.INTERNAL_PROJECT

    @staticmethod
    def rm_managed_q():
        """Q matching slots Resource Manager owns (see :attr:`rm_managed`)."""
        return models.Q(rm_inbound__record__direction=RMSyncDirection.PULL)

    @property
    def rm_managed(self):
        """Imported from Resource Manager for someone RM is the source of truth
        for (a PULL sync). Read-only here: a change in CHAOTICA would be
        overwritten, or the item re-imported, on the next sync."""
        if not self.pk:
            return False
        from django.core.exceptions import ObjectDoesNotExist

        try:
            inbound = self.rm_inbound
        except ObjectDoesNotExist:
            return False
        return inbound.record.direction == RMSyncDirection.PULL

    def is_leave(self):
        # Annual leave is created & owned by a LeaveRequest, so it must be
        # managed there (not edited directly on the scheduler).
        return self.slot_type_id == DefaultTimeSlotTypes.LEAVE

    def is_internal(self):
        return (
            self.slot_type_id != DefaultTimeSlotTypes.DELIVERY
            and self.slot_type_id != DefaultTimeSlotTypes.INTERNAL_PROJECT
        )

    def __str__(self):
        # There is no rhyme or reason for this...
        if self.is_delivery():
            tentative = "Tentative" if not self.is_confirmed() else ""
            onsite = "Onsite" if self.is_onsite else ""
            seperator = ", " if tentative and onsite else ""
            extra = (
                "({}{}{})".format(tentative, seperator, onsite)
                if tentative or onsite
                else ""
            )
            phase = self.phase_or_none
            return "{}: {} {}".format(
                str(phase) if phase else "(deleted phase)",
                self.get_deliveryRole_display(),
                extra,
            )
        elif self.is_project():
            return "{}: {}".format(
                str(self.project.id),
                self.project.title,
            )
        else:
            return "{}: {} ({})".format(self.user, self.slot_type.name, self.start)

    def get_schedule_title(self):
        if self.is_delivery():
            return str(self)
        elif self.is_project():
            return "{}".format(
                self.project.title,
            )
        elif self.slot_type_id == DefaultTimeSlotTypes.LEAVE:
            if self.leaverequest.first():
                return "{}".format(
                    self.leaverequest.first().get_type_of_leave_display(),
                )
            else:
                return "Leave"
        else:
            return "{}".format(self.slot_type.name)

    def get_short_schedule_title(self):
        if self.is_delivery():
            return str(self)
        else:
            return self.slot_type.name

    def get_schedule_slot_colour(self, schedule_colours=None):
        if not schedule_colours:
            schedule_colours = {
                "SCHEDULE_COLOR_PHASE_CONFIRMED_AWAY": config.SCHEDULE_COLOR_PHASE_CONFIRMED_AWAY,
                "SCHEDULE_COLOR_PHASE_CONFIRMED": config.SCHEDULE_COLOR_PHASE_CONFIRMED,
                "SCHEDULE_COLOR_PHASE_AWAY": config.SCHEDULE_COLOR_PHASE_AWAY,
                "SCHEDULE_COLOR_PHASE": config.SCHEDULE_COLOR_PHASE,
                "SCHEDULE_COLOR_PROJECT": config.SCHEDULE_COLOR_PROJECT,
                "SCHEDULE_COLOR_INTERNAL": config.SCHEDULE_COLOR_INTERNAL,
            }
        if self.is_delivery():
            if self.is_confirmed():
                return (
                    schedule_colours["SCHEDULE_COLOR_PHASE_CONFIRMED_AWAY"]
                    if self.is_onsite
                    else schedule_colours["SCHEDULE_COLOR_PHASE_CONFIRMED"]
                )
            else:
                return (
                    schedule_colours["SCHEDULE_COLOR_PHASE_AWAY"]
                    if self.is_onsite
                    else schedule_colours["SCHEDULE_COLOR_PHASE"]
                )
        elif self.is_project():
            return schedule_colours["SCHEDULE_COLOR_PROJECT"]
        else:
            # If no phase attached... always confirmed ;)
            return schedule_colours["SCHEDULE_COLOR_INTERNAL"]

    def get_schedule_slot_text_colour(self, bg_colour=None):
        if not bg_colour:
            bg_colour = self.get_schedule_slot_colour()
        color = bg_colour[1:]

        hex_red = int(color[0:2], base=16)
        hex_green = int(color[2:4], base=16)
        hex_blue = int(color[4:6], base=16)

        luminance = hex_red * 0.2126 + hex_green * 0.7152 + hex_blue * 0.0722
        if luminance < 140:
            return "white"
        else:
            return "black"

    def overlapping_slots(self):
        # Returns all slots that overlap this user
        return (
            TimeSlot.objects.filter(user=self.user)
            .filter(end__gte=self.start, start__lte=self.end)
            .exclude(pk=self.pk)
        )

    def get_schedule_json(self, url=None, schedule_colours=None, compressed_view=False):
        if not url:
            url = self.get_target_url()

        data = {
            "id": self.pk,
            "title": self.get_schedule_title(),
            "resourceId": self.user.pk,
            "start": self.start,
            "end": self.end,
            "slot_type_ID": self.slot_type.pk,
            "slot_type_name": self.slot_type.name,
            "url": url,
            "userId": self.user.pk,
            "backgroundColor": self.get_schedule_slot_colour(
                schedule_colours=schedule_colours
            ),
            "classNames": "p-1 rounded-3",
            # Annual leave is owned by its leave request, so it's read-only in
            # the scheduler; every other slot type can be edited/moved here.
            "can_edit": not self.is_leave(),
            "is_comment": False,
        }

        if compressed_view:
            data["classNames"] += " fc-title-nowrap"

        if self.rm_managed:
            data["can_edit"] = False
            data["rm_managed"] = True
            data["locked_reason"] = RM_MANAGED_MESSAGE

        # Booking guard: delivery slots on finished phases (or inactive jobs)
        # are locked on the timeline, with the reason shown. Slots on a Draft
        # phase aren't locked - they're pencilled in, waiting for the scope to
        # be signed off - so they stay editable and say so instead.
        if self.is_delivery() and self.phase_id:
            reason = self.phase.booking_block_reason(existing=True)
            if reason:
                data["can_edit"] = False
                data["locked_reason"] = reason
            elif self.phase.awaiting_signoff():
                data["pending_reason"] = PENDING_SIGNOFF_MESSAGE

        # Draft styling: a delivery slot on a not-yet-confirmed phase — or a slot on a
        # Tentative-state project — is a "proposed" booking; render it as a dashed ghost so
        # it's clearly distinct from committed work on the timeline.
        from ..enums import ProjectState

        if self.is_delivery() and not self.is_confirmed():
            data["classNames"] += " sched-slot-tentative"
            data["is_tentative"] = True
        elif (
            self.is_project()
            and self.project
            and self.project.state == ProjectState.TENTATIVE
        ):
            data["classNames"] += " sched-slot-tentative"
            data["is_tentative"] = True

        data["textColor"] = self.get_schedule_slot_text_colour(data["backgroundColor"])

        if self.is_delivery() and self.phase_or_none:
            phase = self.phase_or_none
            data["deliveryRole"] = self.deliveryRole
            data["phaseId"] = phase.pk
            data["edit_url"] = reverse(
                "change_job_schedule_slot",
                kwargs={"slug": phase.job.slug, "pk": self.pk},
            )
            data["viewURL"] = phase.get_absolute_url()
        elif self.is_project():
            data["projectId"] = self.project.pk
            data["edit_url"] = reverse(
                "change_scheduler_slot",
                kwargs={"pk": self.pk},
            )
        else:
            data["edit_url"] = reverse(
                "change_scheduler_slot",
                kwargs={"pk": self.pk},
            )
        return data

    def _business_membership(self):
        """The user's primary org membership, memoised on the user instance.

        Business-hours resolution reads the same membership for every slot the
        user owns — and, via :func:`slot_daily_hours`, once per calendar day of
        each multi-day slot through ephemeral sub-slots that share this
        ``user``. Fetching it once per user (with the ``unit`` joined) instead
        of once per call turns the allocation/analytics roll-up from thousands
        of queries into a handful. ``None`` (no membership) is cached too.
        """
        user = self.user
        if not hasattr(user, "_business_membership_cache"):
            user._business_membership_cache = (
                user.unit_memberships.select_related("unit").first()
            )
        return user._business_membership_cache

    def _get_business_tz(self, org=None):
        """Resolve timezone for business hours: org unit → user pref → UTC."""
        if org is None:
            org = self._business_membership()
        if org and getattr(org.unit, "businessHours_timezone", None):
            return zoneinfo.ZoneInfo(org.unit.businessHours_timezone)
        if self.user.pref_timezone:
            return zoneinfo.ZoneInfo(self.user.pref_timezone)
        return zoneinfo.ZoneInfo("UTC")

    def get_business_hours(self):
        """
        Calculate business hours for a timeslot, accounting for lunch breaks.
        Returns the number of billable hours, excluding non-business hours and lunch breaks.
        """
        import datetime

        unit = "hour"
        org = self._business_membership()

        # Resolve the timezone that business hours are defined in, and convert
        # slot times to that timezone so wall-clock comparisons are correct
        # across DST transitions.
        local_tz = self._get_business_tz(org)
        local_start = self.start.astimezone(local_tz)
        local_end = self.end.astimezone(local_tz)

        # Get business hours boundaries
        if org:
            business_start_time = org.unit.businessHours_startTime
            business_end_time = org.unit.businessHours_endTime
            lunch_start_time = org.unit.businessHours_lunch_startTime
            lunch_end_time = org.unit.businessHours_lunch_endTime
        else:
            # Default business hours if no organization
            business_start_time = datetime.time(9, 0)  # 9:00 AM
            business_end_time = datetime.time(17, 30)  # 5:30 PM
            lunch_start_time = datetime.time(12, 0)  # 12:00 PM
            lunch_end_time = datetime.time(13, 0)  # 1:00 PM

        # Calculate lunch duration from start and end times (pure clock-time arithmetic)
        lunch_duration = (
            lunch_end_time.hour * 60
            + lunch_end_time.minute
            - lunch_start_time.hour * 60
            - lunch_start_time.minute
        ) / 60.0  # in hours

        # Calculate raw business hours using local-time datetimes
        if org:
            raw_hours = businessDuration(
                local_start,
                local_end,
                unit=unit,
                starttime=business_start_time,
                endtime=business_end_time,
            )
        else:
            raw_hours = businessDuration(local_start, local_end, unit=unit)

        # Count the number of lunch breaks to subtract
        lunch_breaks_count = 0

        # For multi-day slots, we need to count lunch breaks for each day
        current_date = local_start.date()
        end_date = local_end.date()

        while current_date <= end_date:
            # Create datetime objects for this day's business hours and lunch period
            # Using local_tz so wall-clock times are correct for DST
            day_business_start = datetime.datetime.combine(
                current_date, business_start_time
            ).replace(tzinfo=local_tz)
            day_business_end = datetime.datetime.combine(
                current_date, business_end_time
            ).replace(tzinfo=local_tz)
            day_lunch_start = datetime.datetime.combine(
                current_date, lunch_start_time
            ).replace(tzinfo=local_tz)
            day_lunch_end = datetime.datetime.combine(
                current_date, lunch_end_time
            ).replace(tzinfo=local_tz)

            # Check if this day's timeslot overlaps with lunch
            day_slot_start = (
                max(local_start, day_business_start)
                if current_date == local_start.date()
                else day_business_start
            )
            day_slot_end = (
                min(local_end, day_business_end)
                if current_date == local_end.date()
                else day_business_end
            )

            # Only count lunch if the day's business hours aren't empty
            if day_slot_start < day_slot_end:
                # Check if lunch overlaps with today's business hours for this slot
                if day_slot_start < day_lunch_end and day_slot_end > day_lunch_start:
                    # Calculate how much of lunch break is within the slot
                    lunch_overlap_start = max(day_slot_start, day_lunch_start)
                    lunch_overlap_end = min(day_slot_end, day_lunch_end)
                    lunch_overlap_hours = (
                        lunch_overlap_end - lunch_overlap_start
                    ).total_seconds() / 3600

                    # Add the overlapping portion to our count (usually 1.0 for a full day)
                    if lunch_duration:
                        lunch_breaks_count += lunch_overlap_hours / lunch_duration

            # Move to next day
            current_date += datetime.timedelta(days=1)

        # Subtract lunch breaks from raw business hours
        adjusted_hours = raw_hours - lunch_breaks_count

        # Ensure we don't return negative hours
        return Decimal(max(0, adjusted_hours))

    def get_daily_business_hours(self):
        """Business hours worked per calendar day: ``{date: Decimal}``.

        Thin wrapper over :func:`chaotica_utils.utils.slot_daily_hours` — see
        there for the split-at-midnight semantics. Kept as a method so callers
        holding a slot instance can ask it directly.
        """
        from chaotica_utils.utils import slot_daily_hours

        return slot_daily_hours(self)

    def cost(self, rates=None):
        """This slot's staff cost: its hours at the rate in force on its start
        date. ``rates`` is an optional preloaded ``[UserCost]`` for the slot's
        user, newest first (UserCost's default ordering)."""
        if rates is None:
            rates = list(UserCost.objects.filter(user_id=self.user_id))
        start = self.start.date() if hasattr(self.start, "date") else self.start
        # Newest first, so the first one in force is the current rate. (This
        # used .last(), which with that ordering picked the OLDEST rate.)
        cost = next((r for r in rates if r.effective_from <= start), None)
        if cost:
            hours = Decimal(self.get_business_hours())
            return round(Decimal(cost.cost_per_hour * hours), 2)
        return 0  # No cost assigned!

    def is_confirmed(self):
        if not self.is_delivery():
            # If no phase attached... always confirmed ;)
            return True
        else:
            # Phase attached - only proceed if scheduling confirmed on phase.
            # A dangling phase (deleted out from under the slot) can't be
            # confirmed, so treat it as tentative rather than crashing.
            phase = self.phase_or_none
            if phase is None:
                return False
            return phase.status >= PhaseStatuses.SCHEDULED_CONFIRMED

    def get_target_url(self):
        if self.is_delivery() and self.phase_or_none:
            return self.phase_or_none.get_absolute_url()
        if self.is_project():
            return self.project.get_absolute_url()
        # Eventually return more useful URLs... but for now, return home.
        return ext_reverse(reverse("home"))

    def _slot_audit_descriptor(self):
        """Human label describing this slot for a schedule audit message."""
        who = self.user.get_full_name()
        start = dj_timezone.localtime(self.start).strftime("%Y-%m-%d")
        end = dj_timezone.localtime(self.end).strftime("%Y-%m-%d")
        if self.is_delivery():
            what = self.get_deliveryRole_display()
        elif self.is_project() and self.project_id:
            what = self.project.title
        else:
            what = self.slot_type.name
        return "{} ({}) {} to {}".format(who, what, start, end)

    def _schedule_audit_targets(self):
        """Objects a schedule AuditEvent for this slot should target.

        Delivery slots attach to both the job and the phase (so the change
        shows on each Activity tab); project slots to their project; everything
        else (internal, leave, training, …) to the owning user, whose profile
        is the natural home for "my schedule changed". Falls back to the owning
        user whenever the expected relation is missing.
        """
        if self.is_delivery():
            phase = self.phase_or_none
            if phase:
                return [phase.job, phase]
        elif self.is_project() and self.project_id:
            return [self.project]
        return [self.user]

    def _log_schedule_change(self, msg):
        """Write a SCHEDULE-category audit event for this slot to each target.

        Covers every slot type (delivery, project, internal, leave, …) so the
        Activity Log's "Schedule" filter reflects all schedule mutations. The
        write is best-effort — ``log_system_activity`` swallows its own errors,
        so auditing never breaks a slot save/delete.
        """
        from chaotica_utils.models import AuditCategory, AuditVerb

        current_user = get_current_user()
        for target in self._schedule_audit_targets():
            log_system_activity(
                target,
                msg,
                author=current_user,
                category=AuditCategory.SCHEDULE,
                verb=AuditVerb.SCHEDULE,
            )

    def delete(self):
        phase = self.phase

        # Record the schedule change before the row (and its relations) go away.
        self._log_schedule_change(
            "Slot deleted: {}".format(self._slot_audit_descriptor())
        )

        super(TimeSlot, self).delete()
        if self.is_delivery():
            # Skip the auto-revert when the phase itself is being torn down
            # (cancelled/postponed/deleted). Those transitions delete their
            # slots inside the FSM transition body, at which point phase.status
            # is still the source status (SCHEDULED_*), so without this guard
            # removing the last slot would fire a spurious "moved to Pending
            # Scheduling" transition + notification before the phase lands on
            # its real target status.
            if getattr(phase, "_suppress_status_revert", False):
                return
            # Ok we're deleted... move the phase back to pending if it's now empty
            phase.revert_to_pending_if_unscheduled()
            # Re-derive the start/QA/delivery dates from what's left. Only the
            # date columns are written: a full phase save() costs ~190 queries
            # in signals, which a bulk delete would pay per slot.
            if not _defer_phase_dates(phase.pk):
                phase.refresh_stored_dates()

    def save(self, *args, allow_closed_phase=False, **kwargs):
        if self.start > self.end:
            raise ValidationError("End time must come after the start")

        # Track if this is a new object or an update
        is_new = self.pk is None

        # For updates, fetch the old values before saving
        old_start = None
        old_end = None
        old_user = None
        old_role = None
        old_slot_type = None
        old_phase = None
        in_db = False
        if not is_new:
            try:
                old_instance = TimeSlot.objects.get(pk=self.pk)
                in_db = True
                old_start = old_instance.start
                old_end = old_instance.end
                old_user = old_instance.user
                old_role = old_instance.get_deliveryRole_display()
                old_slot_type = old_instance.slot_type
                old_phase = old_instance.phase
            except TimeSlot.DoesNotExist:
                pass

        # Hard integrity guard for every write (incl. imports of historical
        # bookings): no new or re-pointed slots on closed phases/jobs. The
        # stricter user-facing rule (Draft / Completed / Delivered phases,
        # inactive jobs, and moving existing slots) is applied by the scheduler
        # tooling via Phase.booking_block_reason(). ``allow_closed_phase`` is for
        # splitting an existing booking.
        old_phase_id = old_phase.pk if old_phase else None
        phase_changed = in_db and old_phase_id != self.phase_id
        if (
            self.is_delivery()
            and self.phase_id
            and (not in_db or phase_changed)
            and not allow_closed_phase
            and self.phase.is_closed_for_booking()
        ):
            raise ValidationError(
                "{} is closed (or its job is), so it can't be scheduled.".format(
                    self.phase
                )
            )

        super(TimeSlot, self).save(*args, **kwargs)

        # Moving a slot to another phase may leave the old one with nothing booked.
        if phase_changed and old_phase is not None:
            old_phase.revert_to_pending_if_unscheduled()

        # Record the schedule change for every slot type (delivery, project,
        # internal, leave, …) so the Activity Log's "Schedule" filter is complete.
        if is_new:
            msg = "Slot created: {}".format(self._slot_audit_descriptor())
        else:
            # Build a descriptive message from whatever actually changed.
            changes = []
            if old_user and old_user != self.user:
                changes.append(
                    f"user: {old_user.get_full_name()} → {self.user.get_full_name()}"
                )
            if old_slot_type and old_slot_type != self.slot_type:
                changes.append(f"type: {old_slot_type.name} → {self.slot_type.name}")
            # deliveryRole only carries meaning for delivery slots.
            if (
                self.is_delivery()
                and old_role
                and old_role != self.get_deliveryRole_display()
            ):
                changes.append(f"role: {old_role} → {self.get_deliveryRole_display()}")
            if old_start and old_start != self.start:
                changes.append(
                    f"start: {dj_timezone.localtime(old_start).strftime('%Y-%m-%d')} → {dj_timezone.localtime(self.start).strftime('%Y-%m-%d')}"
                )
            if old_end and old_end != self.end:
                changes.append(
                    f"end: {dj_timezone.localtime(old_end).strftime('%Y-%m-%d')} → {dj_timezone.localtime(self.end).strftime('%Y-%m-%d')}"
                )

            if changes:
                msg = f"Slot updated: {', '.join(changes)}"
            else:
                msg = "Slot updated: {}".format(self._slot_audit_descriptor())
        self._log_schedule_change(msg)

        if self.is_delivery():
            # Lets see if we need to update our parent phase
            if self.phase and self.phase.status == PhaseStatuses.PENDING_SCHED:
                # lets move to scheduled tentative!
                if self.phase.can_to_sched_tentative():
                    self.phase.to_sched_tentative()

            # Lets update the dates in case... (once at the end, in a bulk change)
            if not _defer_phase_dates(self.phase_id):
                self.phase.save()
