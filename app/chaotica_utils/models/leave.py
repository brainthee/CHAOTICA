from django.db import models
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

    class Meta:
        verbose_name = "Leave Request"
        ordering = ["-start_date"]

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
        """Working days this leave covers. ``start`` / ``end`` (aware datetimes)
        clip it to a window, so leave in progress or spanning a leave-year
        boundary counts only its share of each side."""
        unit = "hour"
        days = 0
        clip_start = max(self.start_date, start) if start else self.start_date
        clip_end = min(self.end_date, end) if end else self.end_date
        if clip_end <= clip_start:
            return 0
        working_hours = self.user.get_working_hours()

        # Resolve business hours timezone: org unit → user pref → UTC
        org = self.user.unit_memberships.filter(left_date__isnull=True).first()
        if org and getattr(org.unit, "businessHours_timezone", None):
            local_tz = pytz.timezone(org.unit.businessHours_timezone)
        elif self.user.pref_timezone:
            local_tz = pytz.timezone(self.user.pref_timezone)
        else:
            local_tz = pytz.UTC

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
            leads = people.filter(units_lead__in=unit_ids).distinct()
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
        email = (config.LEAVE_FALLBACK_APPROVER or "").strip()
        if email:
            return people.filter(email__iexact=email)
        return User.objects.none()

    def get_approvers(self):
        """Who this request goes to: the requester's active manager and
        acting manager, or :meth:`get_fallback_approvers` when neither is active."""
        from ..models import User

        managers = self.user.get_active_managers()
        if managers:
            return User.objects.filter(pk__in=[m.pk for m in managers])
        return self.get_fallback_approvers()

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
        return False

    def send_request_notification(self):
        from notifications.utils import AppNotification

        notification = AppNotification(
            notification_type=NotificationTypes.LEAVE_SUBMITTED,
            title=f"Leave Requested - {self.user}",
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
            title=f"Leave Approved",
            message=f"Your leave ({self.start_date} - {self.end_date}) has been approved!",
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
            title=f"Leave Rejected",
            message=f"Your leave ({self.start_date} - {self.end_date}) has been declined. Please contact {self.declined_by} for information.",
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
            title=f"Leave Cancelled",
            message=f"Your leave ({self.start_date} - {self.end_date}) has been cancelled.",
            email_template="emails/leave_cancelled.html",
            link=reverse("view_own_leave"),
            entity_type=self.__class__.__name__,
            entity_id=self.pk,
            metadata={},
        )

        send_notifications(notification)

    def authorise(self, approved_by):
        from jobtracker.models.timeslot import TimeSlot, TimeSlotType

        if self.cancelled:
            # Can't auth at this stage
            return False
        if not self.authorised:
            # Set our important fields
            self.authorised = True
            self.authorised_by = approved_by
            self.authorised_on = timezone.now()
            # Lets add the timeslot...
            ts, ts_created = TimeSlot.objects.get_or_create(
                user=self.user,
                start=self.start_date,
                end=self.end_date,
                slot_type=TimeSlotType.get_builtin_object(DefaultTimeSlotTypes.LEAVE),
            )
            self.timeslot = ts
            self.save()
            from ..audit import record_audit
            from ..models import AuditVerb, AuditCategory

            record_audit(
                self,
                AuditVerb.STATUS_CHANGE,
                message=f"Leave request approved for {self.user}",
                actor=approved_by,
                category=AuditCategory.WORKFLOW,
                changes={"authorised": [False, True]},
            )
            self.send_approved_notification()

    def decline(self, declined_by):
        pass

        if self.authorised or self.cancelled:
            # Can't decline at this stage
            return False
        if not self.declined:
            # Set our important fields
            self.declined = True
            self.declined_by = declined_by
            self.declined_on = timezone.now()
            self.save()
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

    def cancel(self):
        from jobtracker.models.timeslot import TimeSlot, TimeSlotType

        if not self.cancelled:
            # Set our important fields
            self.cancelled = True
            self.cancelled_on = timezone.now()
            self.authorised = False
            self.declined = False
            # Lets delete the timeslot...
            if self.timeslot:
                self.timeslot.delete()
            self.save()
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
