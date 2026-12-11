from django.db import models
from jobtracker.enums import TimeSlotDeliveryRole, PhaseStatuses
from django_fsm import FSMIntegerField, transition, can_proceed
from django.conf import settings
from constance import config
from django.utils import timezone
from chaotica_utils.utils import unique_slug_generator
from django.urls import reverse
from simple_history.models import HistoricalRecords
from django.db.models import Exists, OuterRef, Q
from django.contrib.contenttypes.fields import GenericRelation
from model_utils.fields import MonitorField
from django.db.models import JSONField
from bs4 import BeautifulSoup
from django.contrib import messages
from chaotica_utils.models import AuditCategory, AuditVerb, Note, User
from notifications.enums import NotificationTypes
from notifications.utils import AppNotification, send_notifications
from chaotica_utils.views.common import log_system_activity
from datetime import timedelta
from decimal import Decimal
from django_bleach.models import BleachField
from ..models.job import Job, _acting_user
from ..enums import (
    BOOL_CHOICES,
    TechQARatings,
    PresQARatings,
    FeedbackType,
    JobStatuses,
)
from guardian.shortcuts import get_objects_for_user


def _job_is_open(phase):
    """FSM condition: forward phase transitions need a job that isn't closed
    (lost/deleted/archived). Completed jobs still allow legacy phases to move."""
    return phase.job.status not in JobStatuses.CLOSED_STATUSES


def _needs_qa(phase):
    """FSM condition for every QA transition: phases with no reports, or whose
    report is left on client site, don't go through QA in Chaotica (any on-site
    QA isn't logged here). They go straight from In Progress to Completed."""
    return phase.should_do_qa()


def _qa_done_or_not_needed(phase):
    """FSM condition for completing: from In Progress / Pres QA as normal; from
    any other QA status only when the phase doesn't need QA (e.g. its report
    was marked as left on site after it was sent to QA)."""
    if phase.status in (PhaseStatuses.IN_PROGRESS, PhaseStatuses.QA_PRES):
        return True
    return not phase.should_do_qa()


# Statuses a phase can be cancelled/postponed from. Closed phases
# (cancelled/postponed/deleted/archived) can't be revived this way.
OPEN_PHASE_STATUSES = [
    s for s, _ in PhaseStatuses.CHOICES if s not in PhaseStatuses.INACTIVE_STATUSES
]


class PhaseManager(models.Manager):

    def phases_with_unit_permission(
        self,
        user,
        perm,
        phase_statuses=PhaseStatuses.ACTIVE_STATUSES,
        job_statuses=JobStatuses.ACTIVE_STATUSES,
    ):
        from ..models import OrganisationalUnit

        units = get_objects_for_user(user, perm, klass=OrganisationalUnit)

        matches = self.filter(
            Q(job__unit__in=units),
            status__in=phase_statuses,  # Include active phase statuses only
            job__status__in=job_statuses,  # Include active job statuses only
        )
        return matches

    def phases_for_user(
        self,
        user,
        phase_statuses=PhaseStatuses.ACTIVE_STATUSES,
        job_statuses=JobStatuses.ACTIVE_STATUSES,
    ):
        # Job's we're interested in:
        # - Scheduled on
        # - Lead/Author of
        # - Scoped while before scoping approved
        from .timeslot import TimeSlot

        # Exists, not a timeslot join: no row fan-out to DISTINCT away.
        matches = self.filter(
            Q(Exists(TimeSlot.objects.filter(phase=OuterRef("pk"), user=user)))
            | Q(report_author=user)  # Filter for report author
            | Q(project_lead=user),  # filter for lead
            status__in=phase_statuses,  # Include active phase statuses only
            job__status__in=job_statuses,  # Include active job statuses only
        )
        return matches


class Phase(models.Model):
    """
    Desribes a Phase of a :model:`jobtracker.Job`.
    """

    objects = PhaseManager()
    job = models.ForeignKey(
        Job, related_name="phases", on_delete=models.CASCADE, help_text="The parent job"
    )

    ################
    ## Auto Fields
    ################
    slug = models.SlugField(null=False, default="", unique=True)
    phase_id = models.CharField(max_length=100, unique=True, verbose_name="Phase ID")
    history = HistoricalRecords()

    ################
    ## Main Fields
    ################
    phase_number = models.IntegerField(db_index=True, default=0)
    title = models.CharField(max_length=200)
    service = models.ForeignKey(
        "Service",
        null=True,
        blank=True,
        related_name="phases",
        on_delete=models.PROTECT,
        help_text="Associated service to be delivered from this Phase",
    )
    description = BleachField(blank=True, null=True, default="")
    status = FSMIntegerField(
        choices=PhaseStatuses.CHOICES, db_index=True, default=PhaseStatuses.DRAFT
    )

    ################
    ## Misc Fields
    ################
    data = JSONField(verbose_name="Data", null=True, blank=True, default=dict)
    is_imported = models.BooleanField(
        "Imported", default=False, help_text="If this phase was imported"
    )
    notes = GenericRelation(Note)
    links = models.ManyToManyField("Link", related_name="phases", blank=True)

    ################
    ## Phase Detail
    ################
    test_target = BleachField(
        verbose_name="Test Target URL/IPs/Scope", blank=True, null=True
    )
    comm_reqs = BleachField(
        verbose_name="Communication Requirements", blank=True, null=True
    )
    restrictions = BleachField(
        verbose_name="Time restrictions / Special requirements", blank=True, null=True
    )
    scheduling_requirements = BleachField(
        verbose_name="Special requirements for scheduling", blank=True, null=True
    )
    prerequisites = BleachField(verbose_name="Pre-requisites", null=True, blank=True)

    ################
    ## Logistics
    ################
    is_testing_onsite = models.BooleanField("Testing Onsite", default=False)
    is_reporting_onsite = models.BooleanField("Reporting Onsite", default=False)
    location = BleachField(
        verbose_name="Onsite Location", blank=True, null=True, default=""
    )
    number_of_reports = models.IntegerField(
        default=1,
        help_text="If set to 0, this phase will not go through Technical or Presentation QA",
    )
    report_to_be_left_on_client_site = models.BooleanField(default=False)

    ################
    ## Key Users
    ################
    report_author = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        related_name="phase_where_report_author",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
    )
    project_lead = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        related_name="phase_where_project_lead",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
    )
    techqa_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        related_name="techqaed_phases",
        verbose_name="Tech QA by",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
    )
    presqa_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        related_name="presqaed_phases",
        verbose_name="Pres QA by",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
    )

    ################
    ## Flags
    ################
    required_tqa_updates = models.BooleanField("Required TQA Updates", default=False)
    required_pqa_updates = models.BooleanField("Required PQA Updates", default=False)
    was_submitted_late_tqa = models.BooleanField(
        "Submitted late to TQA",
        default=False,
        help_text="Set if the phase was late to TQA",
    )
    was_submitted_late_pqa = models.BooleanField(
        "Submitted late to PQA",
        default=False,
        help_text="Set if the phase was late to PQA",
    )
    was_submitted_late_delivery = models.BooleanField(
        "Submitted late to Delivery",
        default=False,
        help_text="Set if the phase was late to Delivery",
    )

    ################
    ## Deliverable Links
    ################
    linkDeliverable = models.TextField(
        default="",
        null=True,
        blank=True,
        verbose_name="Link to Deliverable",
        help_text="Typically this is the content delivered to the client.",
    )
    linkTechData = models.TextField(
        default="",
        null=True,
        blank=True,
        verbose_name="Link to Technical Data",
        help_text="All data generated during the job.",
    )
    linkReportData = models.TextField(
        default="",
        null=True,
        blank=True,
        verbose_name="Link to Report Data",
        help_text="Data used to generate the report such as checklists or evidence.",
    )

    ########################################################################################
    ## Dates
    ##
    ## Most dates have a `_`, `desired_` and `actual_`
    ## `_` is computed from the schedule and updated each time the schedule changes
    ## `desired_` is a user input date and when it is prefered to start
    ## `actual_` is when the phase started based on state change
    ########################################################################################

    ################
    ## Start Date
    ################

    _start_date = models.DateField(
        "Start Date",
        null=True,
        blank=True,
        help_text="Start date computed from the schedule.",
    )
    desired_start_date = models.DateField(
        "Desired Start Date",
        null=True,
        blank=True,
        help_text="If left blank, this will be automatically determined from scheduled slots",
    )
    actual_start_date = models.DateTimeField(
        "Actual start date",
        null=True,
        blank=True,
        db_index=True,
        help_text="Date the phase actually started based on state change.",
    )

    ################
    ## Delivery Date
    ################

    _delivery_date = models.DateField(
        "Delivery date",
        null=True,
        blank=True,
        db_index=True,
        help_text="Delivery Date computed from schedule",
    )
    desired_delivery_date = models.DateField(
        "Delivery date",
        null=True,
        blank=True,
        db_index=True,
        help_text="If left blank, this will be automatically determined from scheduled slots",
    )
    actual_delivery_date = models.DateTimeField(
        "Actual delivered date",
        null=True,
        blank=True,
        db_index=True,
        help_text="Date the phase actually delivered based on state change.",
    )

    ################
    ## TechQA Date
    ################

    _due_to_techqa = models.DateField(
        "Due to Tech QA",
        null=True,
        blank=True,
        help_text="If left blank, this will be automatically determined from the end of last day of reporting",
    )
    due_to_techqa_set = models.DateField(
        "Due to Tech QA",
        null=True,
        blank=True,
        help_text="If left blank, this will be automatically determined from the end of last day of reporting",
    )
    actual_sent_to_tqa_date = models.DateTimeField(
        "Actual sent to TQA date",
        null=True,
        blank=True,
        db_index=True,
        help_text="Date the report was sent to TQA based on state change",
    )

    ################
    ## PresQA Date
    ################

    _due_to_presqa = models.DateField(
        "Due to Pres QA",
        null=True,
        blank=True,
        help_text="If left blank, this will be automatically determined from the end of last day of reporting plus QA days",
    )
    due_to_presqa_set = models.DateField(
        "Due to Pres QA",
        null=True,
        blank=True,
        help_text="If left blank, this will be automatically determined from the end of last day of reporting plus QA days",
    )
    actual_sent_to_pqa_date = models.DateTimeField(
        "Actual sent to PQA date",
        null=True,
        blank=True,
        db_index=True,
        help_text="Date the report was sent to PQA based on state change",
    )

    ################
    ## Notification Dates
    ################

    notifications_workflow_last_fired = models.DateTimeField(
        "Workflow Notification last sent",
        blank=True,
        null=True,
        help_text="Date the last notification was sent for Workflow",
    )
    notifications_prechecks_late_last_fired = models.DateTimeField(
        "Late Prechecks Notification last sent",
        blank=True,
        null=True,
        help_text="Date the last notification was sent for Late Prechecks",
    )
    notifications_late_tqa_last_fired = models.DateTimeField(
        "Late TQA Notification last sent",
        blank=True,
        null=True,
        help_text="Date the last notification was sent for Late TQA",
    )
    notifications_late_pqa_last_fired = models.DateTimeField(
        "Late PQA Notification last sent",
        blank=True,
        null=True,
        help_text="Date the last notification was sent for Late PQA",
    )
    notifications_late_delivery_last_fired = models.DateTimeField(
        "Late Delivery Notification last sent",
        blank=True,
        null=True,
        help_text="Date the last notification was sent for Late Delivery",
    )

    ################
    ## Misc Dates
    ################

    created_date = models.DateTimeField(
        "Date Created", auto_now_add=True, help_text="Date the phase record was created"
    )
    status_changed_date = MonitorField(monitor="status")
    actual_completed_date = models.DateTimeField(
        "Actual completed date",
        null=True,
        blank=True,
        db_index=True,
        help_text="Date the phase was completed based on state change",
    )
    cancellation_date = models.DateTimeField(
        "Cancelled Date",
        null=True,
        blank=True,
        help_text="When the phase was cancelled based on state change",
    )
    cancelled_with_job = models.BooleanField(
        default=False,
        help_text="Cancelled because its job was marked Lost (reinstating the job brings it back)",
    )
    pre_checks_done_date = models.DateTimeField(
        "Pre-checks Completed Date",
        null=True,
        blank=True,
        help_text="When the pre-checks were completed based on state change",
    )

    last_modified = models.DateTimeField(
        "Last Modified", auto_now=True, help_text="When the phase was last modified"
    )
    last_modified_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        blank=True,
        null=True,
        on_delete=models.SET_NULL,
        help_text="Who last modified the phase",
    )

    ########################################################################################
    ##
    ## Date Methods/Properties
    ##
    ########################################################################################

    def earliest_date(self):
        if self.start_date:
            return self.start_date
        elif self.job.start_date():
            return self.job.start_date()
        else:
            # return today's date
            return timezone.now().today()

    def earliest_scheduled_date(self):
        # Calculate start from first delivery slot
        if self.timeslots.filter(deliveryRole=TimeSlotDeliveryRole.DELIVERY).exists():
            return (
                self.timeslots.filter(deliveryRole=TimeSlotDeliveryRole.DELIVERY)
                .order_by("start")
                .first()
                .start.date()
            )
        else:
            # return today's date
            return timezone.now().today()

    @staticmethod
    def bookable_q(prefix=""):
        """Q for phases whose schedule can be changed: the phase is between
        Pending Scheduling and the end of QA, on an active job (not completed,
        lost, deleted or archived). ``prefix`` (e.g. ``"phase__"``) applies it
        across a relation, such as a TimeSlot queryset."""
        return Q(**{prefix + "status__in": PhaseStatuses.BOOKABLE_STATUSES}) & Q(
            **{prefix + "job__status__in": JobStatuses.ACTIVE_STATUSES}
        )

    @staticmethod
    def reschedulable_q(prefix=""):
        """Q for phases whose *existing* slots can be moved / resized: the
        bookable phases plus Draft ones (pencilled-in bookings made before the
        scope was signed off), on an active job."""
        return Q(
            **{prefix + "status__in": PhaseStatuses.BOOKABLE_STATUSES + [PhaseStatuses.DRAFT]}
        ) & Q(**{prefix + "job__status__in": JobStatuses.ACTIVE_STATUSES})

    def awaiting_signoff(self):
        """Draft phase on an active job: not bookable yet, but its existing
        (pencilled-in) slots can still be tidied up."""
        return (
            self.status == PhaseStatuses.DRAFT
            and self.job.status in JobStatuses.ACTIVE_STATUSES
        )

    def booking_block_reason(self, existing=False):
        """Why this phase's schedule can't be changed, or ``None`` if it can.

        Single source of truth for the booking guard (model save, scheduler
        logic checks, bulk tools, undo and the timeline's locked items).

        ``existing=True`` asks about moving / resizing / restoring slots that
        are already on the phase rather than adding new ones: a Draft phase
        refuses new bookings but lets its pencilled-in slots be tidied up.
        Finished (Completed / Delivered / …) phases and inactive jobs refuse both.
        """
        job = self.job
        if job.status not in JobStatuses.ACTIVE_STATUSES:
            hint = (
                " Reopen the job to change its schedule."
                if job.status == JobStatuses.COMPLETED
                else ""
            )
            return "Its job is {}.{}".format(job.get_status_display(), hint)
        if self.status in PhaseStatuses.BOOKABLE_STATUSES:
            return None
        if self.status == PhaseStatuses.DRAFT:
            if existing:
                return None
            return (
                "It's still Draft — phases can be scheduled once the job's scope "
                "is signed off."
            )
        if self.status in PhaseStatuses.REOPENABLE_STATUSES:
            return "It's {}. Reopen the phase to change its schedule.".format(
                self.get_status_display()
            )
        return "It's {}.".format(self.get_status_display())

    def is_bookable(self):
        return self.booking_block_reason() is None

    def is_closed_for_booking(self):
        """Hard integrity guard used by ``TimeSlot.save`` for every write,
        including system imports of historical bookings: the phase is
        cancelled/postponed/deleted/archived, or its job is lost/deleted/
        archived. The stricter user-facing rule is :meth:`booking_block_reason`."""
        return (
            self.status in PhaseStatuses.INACTIVE_STATUSES
            or self.job.status in JobStatuses.CLOSED_STATUSES
        )

    @property
    def is_dead_end(self):
        """The phase is finished with for good: cancelled, deleted or archived,
        or its job is lost, deleted or archived. People can't be assigned to it.
        (Postponed isn't a dead end: it can be rescheduled.)"""
        return (
            self.status in PhaseStatuses.DEAD_END_STATUSES or self.job.is_dead_end
        )

    DATE_LABELS = (
        ("start_date", "Start"),
        ("due_to_techqa", "Tech QA"),
        ("due_to_presqa", "Pres QA"),
        ("delivery_date", "Delivery"),
    )

    def date_snapshot(self):
        """The dates people see for this phase (set dates win over derived)."""
        return {attr: getattr(self, attr) for attr, _ in self.DATE_LABELS}

    def describe_date_changes(self, before):
        """Plain-English summary of how the shown dates moved since ``before``
        (a :meth:`date_snapshot`), or None if nothing changed."""
        after = self.date_snapshot()
        parts = []
        for attr, label in self.DATE_LABELS:
            old, new = before.get(attr), after.get(attr)
            if old == new:
                continue
            fmt = lambda d: d.strftime("%a %-d %b %Y") if d else "not set"
            parts.append("{} {} \u2192 {}".format(label, fmt(old), fmt(new)))
        if not parts:
            return None
        return "{}: {}".format(self.get_id(), "; ".join(parts))

    def revert_to_pending_if_unscheduled(self):
        """Move a Scheduled phase back to Pending Scheduling once it has no slots."""
        if self.timeslots.exists():
            return
        if self.status in (
            PhaseStatuses.SCHEDULED_CONFIRMED,
            PhaseStatuses.SCHEDULED_TENTATIVE,
        ):
            if self.can_to_pending_sched():
                self.to_pending_sched()
                self.save()

    STORED_DATE_FIELDS = ("_start_date", "_due_to_techqa", "_due_to_presqa", "_delivery_date")

    def refresh_stored_dates(self):
        """Re-derive the stored dates from the schedule and write just those
        columns. Unlike save() this fires no signals (notification
        subscriptions, audit), which matters when many slots change at once."""
        if not self.pk:
            return
        self.update_stored_dates()
        type(self).objects.filter(pk=self.pk).update(
            **{f: getattr(self, f) for f in self.STORED_DATE_FIELDS}
        )

    def update_stored_dates(self):
        """Updates the stored _*_date fields based on the schedule"""

        # If we don't have a PK, we don't exist yet. Dates don't make sense at this stage.
        if not self.pk:
            return

        # Start date first...
        # Calculate start from first delivery slot
        if self.timeslots.filter(deliveryRole=TimeSlotDeliveryRole.DELIVERY).exists():
            self._start_date = (
                self.timeslots.filter(deliveryRole=TimeSlotDeliveryRole.DELIVERY)
                .earliest("start")
                .start
            ).date()
        else:
            # No longer scheduled: drop the stale date so the start_date
            # property falls back to the set/desired dates.
            self._start_date = None

        # Now due to *qa
        # Calculate start from last delivery slot
        if self.timeslots.filter(
            Q(deliveryRole=TimeSlotDeliveryRole.REPORTING)
            | Q(deliveryRole=TimeSlotDeliveryRole.DELIVERY)
        ).exists():
            last_delivery_date = (
                self.timeslots.filter(
                    Q(deliveryRole=TimeSlotDeliveryRole.REPORTING)
                    | Q(deliveryRole=TimeSlotDeliveryRole.DELIVERY)
                )
                .latest("end")
                .end
            ).date()
            self._due_to_techqa = last_delivery_date + timedelta(
                days=config.DAYS_TO_TQA
            )
            self._due_to_presqa = last_delivery_date + timedelta(
                days=config.DAYS_TO_PQA
            )
            self._delivery_date = last_delivery_date + timedelta(
                days=config.DAYS_TO_DELIVERY
            )
        else:
            self._due_to_techqa = None
            self._due_to_presqa = None
            self._delivery_date = None

    @property
    def start_date(self):
        if self.desired_start_date:
            return self.desired_start_date
        elif self._start_date:
            return self._start_date
        else:
            return None

    @property
    def due_to_techqa(self):
        if not self.should_do_qa():
            return None

        if self.due_to_techqa_set:
            return self.due_to_techqa_set

        if self._due_to_techqa:
            return self._due_to_techqa

    @property
    def due_to_presqa(self):
        if not self.should_do_qa():
            return None

        if self.due_to_presqa_set:
            return self.due_to_presqa_set

        if self._due_to_presqa:
            return self._due_to_presqa

    @property
    def delivery_date(self):
        if self.desired_delivery_date:
            return self.desired_delivery_date

        if self._delivery_date:
            return self._delivery_date

    def has_reports(self):
        return self.number_of_reports > 0

    def should_do_qa(self):
        if self.report_to_be_left_on_client_site:
            return False
        if self.number_of_reports == 0:
            return False
        return True

    def _qa_not_tracked(self, notify_request=None):
        """True (with an explanation) when this phase doesn't go through QA, so
        the QA guards can stop early with a clear reason."""
        if self.should_do_qa():
            return False
        if notify_request:
            messages.add_message(
                notify_request,
                messages.ERROR,
                "QA isn't tracked for this phase (no reports, or the report is "
                "left on client site). Set it as Completed instead.",
            )
        return True

    @property
    def is_delivery_late(self):
        # This relies on delivery_date being valid (which needs it manually set or a timeslot...)
        if self.delivery_date:
            # If no reports - there's nothing to deliver!
            if self.should_do_qa():
                # Two ways to be late - it's not delivered yet and it should have been...
                if self.status < PhaseStatuses.DELIVERED:
                    if self.delivery_date < timezone.now().today().date():
                        return True

                # Or it was delivered but beyond the actual time and we still want to mark it as late
                if (
                    self.actual_delivery_date
                    and self.delivery_date < self.actual_delivery_date.date()
                ):
                    return True
        return False

    @property
    def is_tqa_late(self):
        # This relies on due_to_techqa being valid (which needs it manually set or a timeslot...)
        if self.due_to_techqa:
            # Two ways to be late - it's not in tqa yet and it should have been...
            if self.should_do_qa():
                if self.status < PhaseStatuses.QA_TECH:
                    if self.due_to_techqa < timezone.now().today().date():
                        return True

                # Or it was delivered but beyond the actual time and we still want to mark it as late
                if (
                    self.actual_sent_to_tqa_date
                    and self.due_to_techqa < self.actual_sent_to_tqa_date.date()
                ):
                    return True
        return False

    @property
    def is_pqa_late(self):
        # This relies on due_to_presqa being valid (which needs it manually set or a timeslot...)
        if self.due_to_presqa:
            # Two ways to be late - it's not in tqa yet and it should have been...
            if self.should_do_qa():
                if self.status < PhaseStatuses.QA_PRES:
                    if self.due_to_presqa < timezone.now().today().date():
                        return True

                # Or it was delivered but beyond the actual time and we still want to mark it as late
                if (
                    self.actual_sent_to_pqa_date
                    and self.due_to_presqa < self.actual_sent_to_pqa_date.date()
                ):
                    return True
        return False

    @property
    def is_prechecks_late(self):
        if (
            self.status == PhaseStatuses.PRE_CHECKS
            and self.start_date
            and self.start_date < timezone.now().today().date()
        ):
            return True
        return False

    ################
    ## Feedback
    ################
    feedback_scope_correct = models.BooleanField(
        "Was scope correct?", choices=BOOL_CHOICES, default=None, null=True, blank=True
    )
    techqa_report_rating = models.IntegerField(
        "Report rating by person doing tech QA",
        choices=TechQARatings.CHOICES,
        null=True,
        blank=True,
    )
    presqa_report_rating = models.IntegerField(
        "PresQA report rating", choices=PresQARatings.CHOICES, null=True, blank=True
    )

    def feedback_scope(self):
        return self.feedback.filter(feedbackType=FeedbackType.SCOPE)

    def feedback_techqa(self):
        return self.feedback.filter(feedbackType=FeedbackType.TECH)

    def feedback_presqa(self):
        return self.feedback.filter(feedbackType=FeedbackType.PRES)

    ################
    ## Scoping
    ################
    delivery_hours = models.DecimalField(
        "Delivery Hours",
        max_digits=9,
        default=0,
        decimal_places=3,
    )
    reporting_hours = models.DecimalField(
        "Reporting Hours",
        max_digits=9,
        default=0,
        decimal_places=3,
    )
    mgmt_hours = models.DecimalField(
        "Management Hours",
        max_digits=9,
        default=0,
        decimal_places=3,
    )
    qa_hours = models.DecimalField(
        "QA Hours",
        max_digits=9,
        default=0,
        decimal_places=3,
    )
    oversight_hours = models.DecimalField(
        "Oversight Hours",
        max_digits=9,
        default=0,
        decimal_places=3,
    )
    debrief_hours = models.DecimalField(
        "Debrief Hours",
        max_digits=9,
        default=0,
        decimal_places=3,
    )
    contingency_hours = models.DecimalField(
        "Contingency Hours",
        max_digits=9,
        default=0,
        decimal_places=3,
    )
    other_hours = models.DecimalField(
        "Other Hours",
        max_digits=9,
        default=0,
        decimal_places=3,
    )

    ###########################################
    ## Meta/Overrides
    ###########################################

    class Meta:
        ordering = ("-job__id", "phase_number")
        unique_together = ("job", "phase_number")
        verbose_name = "Phase"
        permissions = ()

    def __str__(self):
        return "{id}: {client} - {title}".format(
            id=self.get_id(), client=self.job.client, title=self.title
        )

    def next_phase_number(self):
        """The next free phase number for this phase's job.

        Uses ``max + 1`` rather than ``count + 1`` so gaps in the numbering
        (from hard-deleted phases, manual edits or clones) can't produce a value
        that collides with an existing phase (``unique_together(job, phase_number)``).
        """
        current_max = self.job.phases.aggregate(m=models.Max("phase_number"))["m"]
        return (current_max or 0) + 1

    def save(self, *args, **kwargs):
        if not self.phase_number:
            self.phase_number = self.next_phase_number()
        if not self.phase_id:
            self.phase_id = self.get_id()
        # lets increment the phase_number
        if not self.slug:
            self.slug = unique_slug_generator(self, str(self.phase_id) + self.title)

        # Update dates
        self.update_stored_dates()
        super(Phase, self).save(*args, **kwargs)
        self._reopen_completed_job_if_unfinished()
        from .service import Service

        Service.clear_usage_cache(self.service_id)

    def _reopen_completed_job_if_unfinished(self):
        """Safety net: a completed job must not hide work in flight.

        If this phase is in flight (Pending Scheduling up to Completed) but its
        job is Completed — e.g. it was moved by a path that skipped the guards —
        put the job back In Progress so the phase shows on the dashboard and in
        the QA/delivery queues. Draft phases are ignored: they aren't on any
        queue, and old completed jobs carry many never-started drafts.
        """
        if not (PhaseStatuses.PENDING_SCHED <= self.status < PhaseStatuses.DELIVERED):
            return
        job = self.job
        if job.status != JobStatuses.COMPLETED:
            return
        job.to_reopen_for_phase(
            self,
            reason="automatic — {} is {} but the job was Completed".format(
                self.phase_id, self.get_status_display()
            ),
        )
        job.save()

    def get_absolute_url(self):
        return reverse(
            "phase_detail", kwargs={"slug": self.slug, "job_slug": self.job.slug}
        )

    def get_own_billing_assignments(self):
        """Billing-code assignments attached directly to this phase (override)."""
        return self.billing_code_assignments.select_related("code")

    def get_effective_billing_assignments(self):
        """Billing-code assignments that apply to this phase.

        A phase *overrides* its job's codes: if the phase has any of its own
        assignments they replace the job's for this phase; otherwise the phase
        inherits the job's assignments. (Confirmed decision #1.) Precedent:
        :meth:`UserJobLevel.get_current_level`.
        """
        own = self.get_own_billing_assignments()
        if own.exists():
            return own
        return self.job.get_billing_assignments()

    def has_own_billing_assignments(self):
        return self.billing_code_assignments.exists()

    def has_billing_code(self):
        """True if any code applies to this phase (its own or its job's)."""
        return self.get_effective_billing_assignments().exists()

    @staticmethod
    def missing_billing_code_q():
        """Q for phases with no effective code: none of their own AND none on
        the job. For list/dashboard querysets (no per-phase queries)."""
        from django.db.models import Exists, OuterRef
        from .financial import BillingCodeAssignment

        return ~Exists(
            BillingCodeAssignment.objects.filter(phase=OuterRef("pk"))
        ) & ~Exists(BillingCodeAssignment.objects.filter(job=OuterRef("job")))

    ########################################################################################
    ##
    ## Main Methods
    ##
    ########################################################################################

    def get_id(self):
        return "{job_id}-{phase_number}".format(
            job_id=self.job.id, phase_number=self.phase_number
        )

    def summary(self):
        if self.description:
            soup = BeautifulSoup(self.description, "lxml")
            text = soup.find_all("p")[0].get_text()
            if len(text) > 100:
                text = text.partition(".")[0] + "."
            return text
        else:
            return ""

    def get_user_notes(self):
        return [n for n in self.notes.all() if not n.is_system_note]

    def get_system_notes(self):
        from chaotica_utils.audit import object_audit_events

        return object_audit_events(self)

    def is_confirmed(self):
        return self.status >= PhaseStatuses.SCHEDULED_CONFIRMED

    def is_tentative(self):
        return self.status <= PhaseStatuses.SCHEDULED_TENTATIVE

    @property
    def status_bs_colour(self):
        return PhaseStatuses.BS_COLOURS[self.status][1]

    ###########################################
    ## Schedule Methods
    ###########################################

    def _get_scheduled_totals(self):
        # Iterate timeslots.all() which uses the prefetch cache when available,
        # avoiding per-role filter() calls that bypass the cache.
        if not hasattr(self, '_scheduled_totals_cache'):
            totals = {}
            for slot in self.timeslots.all():
                role = slot.deliveryRole
                totals[role] = totals.get(role, Decimal(0)) + slot.get_business_hours()
            self._scheduled_totals_cache = totals
        return self._scheduled_totals_cache

    def get_all_total_scheduled_by_type(self):
        cache = self._get_scheduled_totals()
        return {role: cache.get(role, Decimal(0)) for role, _ in TimeSlotDeliveryRole.CHOICES}

    def get_total_scheduled_by_type(self, slot_type):
        return self._get_scheduled_totals().get(slot_type, Decimal(0))

    def get_total_scheduled_hours(self):
        total_scheduled = Decimal(0.0)
        for _, sch_hrs in self.get_all_total_scheduled_by_type().items():
            total_scheduled = total_scheduled + Decimal(sch_hrs)
        return round(total_scheduled, 2)
    
    def get_total_scoped_by_type(self, slot_type):
        total_scoped = Decimal(0.0)
        # Ugly.... but yolo
        if slot_type == TimeSlotDeliveryRole.DELIVERY:
            total_scoped = total_scoped + self.delivery_hours
        elif slot_type == TimeSlotDeliveryRole.REPORTING:
            total_scoped = total_scoped + self.reporting_hours
        elif slot_type == TimeSlotDeliveryRole.MANAGEMENT:
            total_scoped = total_scoped + self.mgmt_hours
        elif slot_type == TimeSlotDeliveryRole.QA:
            total_scoped = total_scoped + self.qa_hours
        elif slot_type == TimeSlotDeliveryRole.OVERSIGHT:
            total_scoped = total_scoped + self.oversight_hours
        elif slot_type == TimeSlotDeliveryRole.DEBRIEF:
            total_scoped = total_scoped + self.debrief_hours
        elif slot_type == TimeSlotDeliveryRole.CONTINGENCY:
            total_scoped = total_scoped + self.contingency_hours
        elif slot_type == TimeSlotDeliveryRole.OTHER:
            total_scoped = total_scoped + self.other_hours
        return total_scoped

    def get_total_scoped_hours(self):
        total_scoped = Decimal(0.0)
        for state in TimeSlotDeliveryRole.CHOICES:
            total_scoped = total_scoped + self.get_total_scoped_by_type(state[0])
        return round(total_scoped, 2)

    def get_all_total_scoped_by_type(self):
        data = dict()
        hours_in_day = self.get_hours_in_day()
        for state in TimeSlotDeliveryRole.CHOICES:
            hrs = self.get_total_scoped_by_type(state[0])
            data[state[0]] = {
                "type": state[1],
                "hrs": hrs,
                "days": round(hrs / hours_in_day, 2) if hours_in_day else 0,
            }
        return data

    def get_hours_in_day(self):
        hours = self.job.get_hours_in_day()
        if not hours:
            from django.conf import settings
            hours = Decimal(settings.DEFAULT_HOURS_IN_DAY)
        return hours

    def get_total_scoped_days(self):
        hid = self.get_hours_in_day()
        return round(self.get_total_scoped_hours() / hid, 2) if hid else 0

    def get_total_scheduled_days(self):
        hid = self.get_hours_in_day()
        return round(self.get_total_scheduled_hours() / hid, 2) if hid else 0


    def get_total_scoped_days_by_type(self, slot_type):
        hid = self.get_hours_in_day()
        return round(self.get_total_scoped_by_type(slot_type) / hid, 2) if hid else 0

    def get_total_scheduled_days_by_type(self, slot_type):
        hid = self.get_hours_in_day()
        return round(self.get_total_scheduled_by_type(slot_type) / hid, 2) if hid else 0

    def get_slot_type_usage_perc(self, slot_type):
        # First, get the total for the slot_type
        total_scoped = self.get_total_scoped_by_type(slot_type)
        # Now lets get the scheduled amount
        scheduled = self.get_total_scheduled_by_type(slot_type)
        if scheduled == 0.0:
            return 0
        if total_scoped == 0.0 and scheduled > 0.0:
            # We've scoped 0 but scheduled. Lets make a superficial scope of 1 to show perc inc
            total_scoped = 10
        return round(100 * float(scheduled) / float(total_scoped), 2)

    def get_total_scheduled_perc(self):
        total_hours = self.get_total_scoped_hours()
        if total_hours > 0:
            # get total scheduled hours...
            total_scheduled = sum(self.get_all_total_scheduled_by_type().values())
            return round(100 * float(total_scheduled) / float(total_hours), 2)
        else:
            return 0

    ###########################################
    ## Notification Methods
    ###########################################

    def fire_late_prechecks_notification(self):
        """Fires notifications if late for pre-checks"""
        email_template = "emails/phase_content.html"
        now = timezone.now()

        if self.is_prechecks_late:
            # check if we should or not...
            hours_since = 0
            if self.notifications_prechecks_late_last_fired:
                time_since = now - self.notifications_prechecks_late_last_fired
                hours_since = time_since.days * 24 + time_since.seconds / 3600
            if (
                not self.notifications_prechecks_late_last_fired
                or hours_since > config.PRECHECK_LATE_HOURS
            ):
                # Ok, either it's been greater than config.PRECHECK_LATE_HOURS or we haven't sent it...
                notification = AppNotification(
                    notification_type=NotificationTypes.PHASE_PRECHECKS_OVERDUE,
                    title=f"{self} pre-checks are overdue",
                    message=f"{self} pre-checks have not been completed and is due to start.",
                    email_template=email_template,
                    link=self.get_absolute_url(),
                    entity_type=self.__class__.__name__,
                    entity_id=self.pk,
                    metadata={
                        "phase": self,
                    },
                )
                send_notifications(notification)
                log_system_activity(self, "Sent Overdue Precheck notification")
                self.notifications_prechecks_late_last_fired = now
                self.save()

    def fire_late_to_tqa_notification(self):
        """Fires notifications if late to TQA"""
        email_template = "emails/phase_content.html"
        now = timezone.now()

        if not self.should_do_qa():
            # No reports - nothing to fire!
            return

        if self.is_tqa_late and (
            self.status == PhaseStatuses.IN_PROGRESS
            or self.status == PhaseStatuses.PENDING_TQA
        ):
            # check if we should or not...
            hours_since = 0
            if self.notifications_late_tqa_last_fired:
                time_since = now - self.notifications_late_tqa_last_fired
                hours_since = time_since.days * 24 + time_since.seconds / 3600
            if (
                not self.notifications_late_tqa_last_fired
                or hours_since > config.TQA_LATE_HOURS
            ):
                # Ok, either it's been greater than config.TQA_LATE_HOURS or we haven't sent it...
                notification = AppNotification(
                    notification_type=NotificationTypes.PHASE_LATE_TO_TQA,
                    title=f"{self} is late to Tech QA",
                    message=f"{self} is late to Technical QA. Please ensure you communicate with the team when it will be ready.",
                    email_template=email_template,
                    link=self.get_absolute_url(),
                    entity_type=self.__class__.__name__,
                    entity_id=self.pk,
                    metadata={
                        "phase": self,
                    },
                )
                send_notifications(notification)
                log_system_activity(self, "Sent TQA late notification")
                self.notifications_late_tqa_last_fired = now
                self.save()

    def fire_late_to_pqa_notification(self):
        """Fires notifications if late to PQA"""
        email_template = "emails/phase_content.html"
        now = timezone.now()

        if not self.should_do_qa():
            # No reports - nothing to fire!
            return

        if self.is_pqa_late and (
            self.status == PhaseStatuses.PENDING_PQA
            or self.status == PhaseStatuses.QA_TECH
            or self.status == PhaseStatuses.QA_TECH_AUTHOR_UPDATES
        ):
            # check if we should or not...
            should_send = False
            hours_since = 0
            if self.notifications_late_pqa_last_fired:
                time_since = now - self.notifications_late_pqa_last_fired
                hours_since = time_since.days * 24 + time_since.seconds / 3600
            if (
                not self.notifications_late_pqa_last_fired
                or hours_since > config.PQA_LATE_HOURS
            ):
                # Ok, either it's been greater than config.PQA_LATE_HOURS or we haven't sent it...
                notification = AppNotification(
                    notification_type=NotificationTypes.PHASE_LATE_TO_PQA,
                    title=f"{self} is late to Pres QA",
                    message=f"{self} is late to Presentation QA. Please ensure you communicate with the team when it will be ready.",
                    email_template=email_template,
                    link=self.get_absolute_url(),
                    entity_type=self.__class__.__name__,
                    entity_id=self.pk,
                    metadata={
                        "phase": self,
                    },
                )
                send_notifications(notification)
                log_system_activity(self, "Sent PQA late notification")
                self.notifications_late_pqa_last_fired = now
                self.save()

    def fire_late_to_delivery_notification(self):
        """Fires notifications if late to Delivery"""
        email_template = "emails/phase_content.html"
        now = timezone.now()

        if not self.should_do_qa():
            # No reports - nothing to fire!
            return

        if self.is_delivery_late:
            # check if we should or not...
            hours_since = 0
            if self.notifications_late_delivery_last_fired:
                time_since = now - self.notifications_late_delivery_last_fired
                hours_since = time_since.days * 24 + time_since.seconds / 3600
            if (
                not self.notifications_late_delivery_last_fired
                or hours_since > config.DELIVERY_LATE_HOURS
            ):
                # Ok, either it's been greater than config.PQA_LATE_HOURS or we haven't sent it...
                notification = AppNotification(
                    notification_type=NotificationTypes.PHASE_LATE_TO_DELIVERY,
                    title=f"{self} is late to Delivery",
                    message=f"{self} is late to Delivery. Please ensure you communicate with the team when it will be ready.",
                    email_template=email_template,
                    link=self.get_absolute_url(),
                    entity_type=self.__class__.__name__,
                    entity_id=self.pk,
                    metadata={
                        "phase": self,
                    },
                )
                send_notifications(notification)
                log_system_activity(self, "Sent Delivery late notification")
                self.notifications_late_delivery_last_fired = now
                self.save()

    def refire_status_notification(self):
        """Refire status notifications"""
        self.fire_status_notification(self.status)

    def fire_status_notification(self, target_status):
        """Main status notification method"""
        email_template = "emails/phase_content.html"

        if target_status == PhaseStatuses.PENDING_SCHED:
            # users_to_notify = self.job.unit.get_active_members_with_perm(
            #     "notification_pool_scheduling"
            # )

            notification = AppNotification(
                notification_type=NotificationTypes.PHASE_PENDING_SCHED,
                title=f"{self}: Ready for scheduling",
                message=f"{self}  is ready for Scheduling.",
                email_template=email_template,
                link=self.get_absolute_url(),
                entity_type=self.__class__.__name__,
                entity_id=self.pk,
                metadata={
                    "phase": self,
                },
            )
            send_notifications(
                notification,
                extra_recipients=config.NOTIFICATION_POOL_SCHEDULING_EMAIL_RCPTS,
            )
            # Lets also update the audit log
            # for user in users_to_notify:
            #     log_system_activity(
            #         self,
            #         "Ready for Scheduling notification sent to {target}".format(
            #             target=user.email
            #         ),
            #     )
            if config.NOTIFICATION_POOL_SCHEDULING_EMAIL_RCPTS:
                log_system_activity(
                    self,
                    "Ready for scheduling notification sent to configured scheduling Pool",
                )

        elif target_status == PhaseStatuses.SCHEDULED_CONFIRMED:
            # Notify project team
            # users_to_notify = self.team()

            notification = AppNotification(
                notification_type=NotificationTypes.PHASE_SCHEDULED_CONFIRMED,
                title=f"{self}: Schedule Confirmed",
                message=f"The schedule for {self} is confirmed.",
                email_template=email_template,
                link=self.get_absolute_url(),
                entity_type=self.__class__.__name__,
                entity_id=self.pk,
                metadata={
                    "phase": self,
                },
            )
            send_notifications(notification)

        elif target_status == PhaseStatuses.PRE_CHECKS:
            # Notify project team
            # users_to_notify = self.team()
            notification = AppNotification(
                notification_type=NotificationTypes.PHASE_READY_PRECHECKS,
                title=f"{self}: Ready for Pre-Checks",
                message=f"{self} is ready for Pre-checks",
                email_template=email_template,
                link=self.get_absolute_url(),
                entity_type=self.__class__.__name__,
                entity_id=self.pk,
                metadata={
                    "phase": self,
                },
            )
            send_notifications(notification)

        elif target_status == PhaseStatuses.CLIENT_NOT_READY:
            # Notify project team
            # users_to_notify = self.team()
            notification = AppNotification(
                notification_type=NotificationTypes.PHASE_CLIENT_NOT_READY,
                title=f"{self}: Client Not Ready",
                message=f"{self} has been marked as 'Client Not Ready'!",
                email_template=email_template,
                link=self.get_absolute_url(),
                entity_type=self.__class__.__name__,
                entity_id=self.pk,
                metadata={
                    "phase": self,
                },
            )
            send_notifications(notification)

        elif target_status == PhaseStatuses.READY_TO_BEGIN:
            # Notify project team
            # users_to_notify = self.team()
            notification = AppNotification(
                notification_type=NotificationTypes.PHASE_READY,
                title=f"{self}: Ready To Begin!",
                message=f"Checks have been carried out and {self} is ready to begin.",
                email_template=email_template,
                link=self.get_absolute_url(),
                entity_type=self.__class__.__name__,
                entity_id=self.pk,
                metadata={
                    "phase": self,
                },
            )
            send_notifications(notification)

        elif target_status == PhaseStatuses.IN_PROGRESS:
            # Notify project team
            # users_to_notify = self.team()
            notification = AppNotification(
                notification_type=NotificationTypes.PHASE_IN_PROGRESS,
                title=f"{self}: Started",
                message=f"{self} has started",
                email_template=email_template,
                link=self.get_absolute_url(),
                entity_type=self.__class__.__name__,
                entity_id=self.pk,
                metadata={
                    "phase": self,
                },
            )
            send_notifications(notification)

        elif target_status == PhaseStatuses.PENDING_TQA:
            # Notify qa team
            # if not self.techqa_by:
            #     # users_to_notify = self.job.unit.get_active_members_with_perm(
            #     #     "can_tqa_jobs"
            #     # )
            #     users_to_notify = self.job.unit.get_active_members_with_perm(
            #         "notification_pool_tqa"
            #     )
            # else:
            #     users_to_notify = User.objects.filter(pk=self.techqa_by.pk)

            notification = AppNotification(
                notification_type=NotificationTypes.PHASE_PENDING_TQA,
                title=f"{self}: Ready for Tech QA",
                message=f"{self} is ready for Technical QA",
                email_template=email_template,
                link=self.get_absolute_url(),
                entity_type=self.__class__.__name__,
                entity_id=self.pk,
                metadata={
                    "phase": self,
                },
            )
            send_notifications(
                notification, extra_recipients=config.NOTIFICATION_POOL_TQA_EMAIL_RCPTS
            )

        elif target_status == PhaseStatuses.QA_TECH_AUTHOR_UPDATES:
            # users_to_notify = User.objects.filter(pk=self.report_author.pk)
            notification = AppNotification(
                notification_type=NotificationTypes.PHASE_TQA_UPDATES,
                title=f"{self}: Requires Author Updates",
                message=f"The report for {self} requires technical updates.",
                email_template=email_template,
                link=self.get_absolute_url(),
                entity_type=self.__class__.__name__,
                entity_id=self.pk,
                metadata={
                    "phase": self,
                },
            )
            send_notifications(notification)

        elif target_status == PhaseStatuses.PENDING_PQA:
            # Notify qa team
            # if not self.presqa_by:
            #     # users_to_notify = self.job.unit.get_active_members_with_perm(
            #     #     "can_pqa_jobs"
            #     # )
            #     users_to_notify = self.job.unit.get_active_members_with_perm(
            #         "notification_pool_pqa"
            #     )
            # else:
            #     users_to_notify = User.objects.filter(pk=self.presqa_by.pk)

            notification = AppNotification(
                notification_type=NotificationTypes.PHASE_PENDING_PQA,
                title=f"{self}: Ready for Pres QA",
                message=f"{self} is ready for Presentation QA.",
                email_template=email_template,
                link=self.get_absolute_url(),
                entity_type=self.__class__.__name__,
                entity_id=self.pk,
                metadata={
                    "phase": self,
                },
            )
            send_notifications(
                notification, extra_recipients=config.NOTIFICATION_POOL_PQA_EMAIL_RCPTS
            )

        elif target_status == PhaseStatuses.QA_PRES_AUTHOR_UPDATES:
            # users_to_notify = User.objects.filter(pk=self.report_author.pk)

            notification = AppNotification(
                notification_type=NotificationTypes.PHASE_PQA_UPDATES,
                title=f"{self}: Requires Author Updates",
                message=f"The report for {self} requires presentation updates.",
                email_template=email_template,
                link=self.get_absolute_url(),
                entity_type=self.__class__.__name__,
                entity_id=self.pk,
                metadata={
                    "phase": self,
                },
            )
            send_notifications(notification)

        elif target_status == PhaseStatuses.COMPLETED:
            # Notify project team
            # users_to_notify = self.team()
            notification = AppNotification(
                notification_type=NotificationTypes.PHASE_COMPLETED,
                title=f"{self}: Ready for Delivery",
                message=f"The report for {self} has been QA'd and is ready for delivery.",
                email_template=email_template,
                link=self.get_absolute_url(),
                entity_type=self.__class__.__name__,
                entity_id=self.pk,
                metadata={
                    "phase": self,
                },
            )
            send_notifications(notification)

            # Lets also send feedback
            # users_to_notify = self.team()
            notification = AppNotification(
                notification_type=NotificationTypes.PHASE_FEEDBACK,
                title=f"{self}: Feedback",
                message=f"Feedback is now available for {self}",
                email_template=email_template,
                link=self.get_absolute_url(),
                entity_type=self.__class__.__name__,
                entity_id=self.pk,
                metadata={
                    "phase": self,
                },
            )
            send_notifications(notification)

        elif target_status == PhaseStatuses.POSTPONED:
            # users_to_notify = self.team()
            notification = AppNotification(
                notification_type=NotificationTypes.PHASE_POSTPONED,
                title=f"{self}: Postponed",
                message=f"{self} has been postponed!",
                email_template=email_template,
                link=self.get_absolute_url(),
                entity_type=self.__class__.__name__,
                entity_id=self.pk,
                metadata={
                    "phase": self,
                },
            )
            send_notifications(notification)

    ###########################################
    ## Team Methods
    ###########################################

    def team_pks(self):
        """Gets scheduled users and assigned users (e.g. lead/author/qa etc)

        Returns:
            List[int]: List of PK's
        """
        ids = []
        for slot in self.timeslots.all():
            if slot.user_id not in ids:
                ids.append(slot.user_id)
        if self.job.account_manager and self.job.account_manager.pk not in ids:
            ids.append(self.job.account_manager.pk)
        if self.job.dep_account_manager and self.job.dep_account_manager.pk not in ids:
            ids.append(self.job.dep_account_manager.pk)
        if self.project_lead and self.project_lead.pk not in ids:
            ids.append(self.project_lead.pk)
        if self.report_author and self.report_author.pk not in ids:
            ids.append(self.report_author.pk)
        if self.techqa_by and self.techqa_by.pk not in ids:
            ids.append(self.techqa_by.pk)
        if self.presqa_by and self.presqa_by.pk not in ids:
            ids.append(self.presqa_by.pk)
        return ids

    # Gets scheduled users and assigned users (e.g. lead/author/qa etc)
    def team(self):
        """Gets scheduled users as well as specifically assigned users (lead, author, QA, Account Manager(s))

        Returns:
            User: List of Users
        """
        ids = self.team_pks()
        if ids:
            return User.objects.filter(pk__in=ids)
        else:
            return User.objects.none()

    def team_scheduled(self):
        """Gets all scheduled users

        Returns:
            _type_: _description_
        """
        user_ids = self.timeslots.values_list("user", flat=True).distinct()
        if user_ids:
            return User.objects.filter(pk__in=user_ids)
        else:
            return None

    def follow(self, user):
        """Let a user follow this job/phase to receive notifications"""
        from notifications.models import NotificationSubscription
        from notifications.enums import NotificationTypes

        # Create subscriptions for relevant notification types
        notification_types = [
            NotificationTypes.JOB_STATUS_CHANGE,
            # Add other relevant notification types
        ]

        for notification_type in notification_types:
            NotificationSubscription.objects.get_or_create(
                user=user,
                notification_type=notification_type,
                entity_type=self.__class__.__name__,
                entity_id=self.id,
                defaults={"email_enabled": True, "in_app_enabled": True},
            )

        return True

    def unfollow(self, user):
        """Stop a user from following this job/phase"""
        from notifications.models import NotificationSubscription

        NotificationSubscription.objects.filter(
            user=user, entity_type=self.__class__.__name__, entity_id=self.id
        ).delete()

        return True

    ###########################################
    ## Workflow Methods
    ###########################################
    INVALID_STATE = "Invalid state or permissions."
    MOVED_TO = "Moved to "

    #####################
    ## PENDING_SCHED
    #####################
    @transition(
        field=status,
        source=[
            PhaseStatuses.DRAFT,
            PhaseStatuses.SCHEDULED_TENTATIVE,
            PhaseStatuses.SCHEDULED_CONFIRMED,
            PhaseStatuses.POSTPONED,
        ],
        target=PhaseStatuses.PENDING_SCHED,
        conditions=[_job_is_open],
    )
    def to_pending_sched(self, user=None):
        log_system_activity(
            self,
            self.MOVED_TO + PhaseStatuses.CHOICES[PhaseStatuses.PENDING_SCHED][1],
            author=user,
        )
        self.fire_status_notification(PhaseStatuses.PENDING_SCHED)

    def can_proceed_to_pending_sched(self):
        return can_proceed(self.to_pending_sched)

    def can_to_pending_sched(self, notify_request=None):
        _can_proceed = True
        # Do logic checks

        # Do general check
        can_proceed_result = can_proceed(self.to_pending_sched)
        if not can_proceed_result:
            if notify_request:
                messages.add_message(notify_request, messages.ERROR, self.INVALID_STATE)
            _can_proceed = False
        return _can_proceed

    #####################
    ## SCHEDULED_TENTATIVE
    #####################
    @transition(
        field=status,
        source=[PhaseStatuses.PENDING_SCHED, PhaseStatuses.SCHEDULED_CONFIRMED],
        target=PhaseStatuses.SCHEDULED_TENTATIVE,
        conditions=[_job_is_open],
    )
    def to_sched_tentative(self, user=None):
        log_system_activity(
            self,
            self.MOVED_TO + PhaseStatuses.CHOICES[PhaseStatuses.SCHEDULED_TENTATIVE][1],
            author=user,
        )
        self.fire_status_notification(PhaseStatuses.SCHEDULED_TENTATIVE)

    def can_proceed_to_sched_tentative(self):
        return can_proceed(self.to_sched_tentative)

    def can_to_sched_tentative(self, notify_request=None):
        _can_proceed = True
        # Do logic checks
        # Check we've got slots! Can't move forward if no slots
        if not self.timeslots.all():
            if notify_request:
                messages.add_message(
                    notify_request, messages.ERROR, "No scheduled timeslots."
                )
            _can_proceed = False

        # Do general check
        can_proceed_result = can_proceed(self.to_sched_tentative)
        if not can_proceed_result:
            if notify_request:
                messages.add_message(notify_request, messages.ERROR, self.INVALID_STATE)
            _can_proceed = False
        return _can_proceed

    #####################
    ## SCHEDULED_CONFIRMED
    #####################
    @transition(
        field=status,
        source=[PhaseStatuses.PENDING_SCHED, PhaseStatuses.SCHEDULED_TENTATIVE],
        target=PhaseStatuses.SCHEDULED_CONFIRMED,
        conditions=[_job_is_open],
    )
    def to_sched_confirmed(self, user=None):
        log_system_activity(
            self,
            self.MOVED_TO + PhaseStatuses.CHOICES[PhaseStatuses.SCHEDULED_CONFIRMED][1],
            author=user,
        )
        # Ok, lets update our parent job to pending_start!
        if self.job.can_proceed_to_pending_start():
            self.job.to_pending_start()
            self.job.save()
        self.fire_status_notification(PhaseStatuses.SCHEDULED_CONFIRMED)

    def can_proceed_to_sched_confirmed(self):
        return can_proceed(self.to_sched_confirmed)

    def can_to_sched_confirmed(self, notify_request=None):
        _can_proceed = True
        # Do logic checks
        # Check we've got slots! Can't confirm if no slots...
        if not self.timeslots.all():
            if notify_request:
                messages.add_message(
                    notify_request, messages.ERROR, "No scheduled timeslots."
                )
            _can_proceed = False

        if not self.project_lead:
            if notify_request:
                messages.add_message(notify_request, messages.ERROR, "No project lead.")
            _can_proceed = False

        if not self.report_author and self.has_reports():
            if notify_request:
                messages.add_message(
                    notify_request,
                    messages.ERROR,
                    "More than one report required and no author defined.",
                )
            _can_proceed = False

        if not self.has_reports() and notify_request:
            messages.add_message(
                notify_request, messages.INFO, "Beware - no reports required!"
            )

        # Non-blocking: confirming without a code is allowed, just flagged.
        if notify_request and not self.has_billing_code():
            messages.add_message(
                notify_request,
                messages.INFO,
                "No billing code is set for this phase or its job — time booked "
                "won't be coded.",
            )

        if self.job.status < JobStatuses.SCOPING_COMPLETE:
            if notify_request:
                messages.add_message(
                    notify_request,
                    messages.ERROR,
                    "Parent job not set to "
                    + JobStatuses.CHOICES[JobStatuses.SCOPING_COMPLETE][1],
                )
            _can_proceed = False

        # Do general check
        can_proceed_result = can_proceed(self.to_sched_confirmed)
        if not can_proceed_result:
            if notify_request:
                messages.add_message(notify_request, messages.ERROR, self.INVALID_STATE)
            _can_proceed = False
        return _can_proceed

    #####################
    ## PRE_CHECKS
    #####################
    @transition(
        field=status,
        source=[
            PhaseStatuses.SCHEDULED_CONFIRMED,
        ],
        target=PhaseStatuses.PRE_CHECKS,
        conditions=[_job_is_open],
    )
    def to_pre_checks(self, user=None):
        log_system_activity(
            self,
            self.MOVED_TO + PhaseStatuses.CHOICES[PhaseStatuses.PRE_CHECKS][1],
            author=user,
        )
        self.fire_status_notification(PhaseStatuses.PRE_CHECKS)

    def can_proceed_to_pre_checks(self):
        return can_proceed(self.to_pre_checks)

    def can_to_pre_checks(self, notify_request=None):
        _can_proceed = True
        # Do logic checks

        # Do general check
        can_proceed_result = can_proceed(self.to_pre_checks)
        if not can_proceed_result:
            if notify_request:
                messages.add_message(notify_request, messages.ERROR, self.INVALID_STATE)
            _can_proceed = False
        return _can_proceed

    #####################
    ## CLIENT_NOT_READY
    #####################
    @transition(
        field=status,
        source=[
            PhaseStatuses.PRE_CHECKS,
        ],
        target=PhaseStatuses.CLIENT_NOT_READY,
        conditions=[_job_is_open],
    )
    def to_not_ready(self, user=None):
        log_system_activity(
            self,
            self.MOVED_TO + PhaseStatuses.CHOICES[PhaseStatuses.CLIENT_NOT_READY][1],
            author=user,
        )
        self.fire_status_notification(PhaseStatuses.CLIENT_NOT_READY)

    def can_proceed_to_not_ready(self):
        return can_proceed(self.to_not_ready)

    def can_to_not_ready(self, notify_request=None):
        _can_proceed = True
        # Do logic checks

        # Do general check
        can_proceed_result = can_proceed(self.to_not_ready)
        if not can_proceed_result:
            if notify_request:
                messages.add_message(notify_request, messages.ERROR, self.INVALID_STATE)
            _can_proceed = False
        return _can_proceed

    #####################
    ## READY_TO_BEGIN
    #####################
    @transition(
        field=status,
        source=[PhaseStatuses.PRE_CHECKS, PhaseStatuses.CLIENT_NOT_READY],
        target=PhaseStatuses.READY_TO_BEGIN,
        conditions=[_job_is_open],
    )
    def to_ready(self, user=None):
        log_system_activity(
            self,
            self.MOVED_TO + PhaseStatuses.CHOICES[PhaseStatuses.READY_TO_BEGIN][1],
            author=user,
        )
        self.pre_checks_done_date = timezone.now()
        self.fire_status_notification(PhaseStatuses.READY_TO_BEGIN)

    def can_proceed_to_ready(self):
        return can_proceed(self.to_ready)

    def can_to_ready(self, notify_request=None):
        _can_proceed = True
        # Do logic checks

        # Do general check
        can_proceed_result = can_proceed(self.to_ready)
        if not can_proceed_result:
            if notify_request:
                messages.add_message(notify_request, messages.ERROR, self.INVALID_STATE)
            _can_proceed = False
        return _can_proceed

    #####################
    ## IN_PROGRESS
    #####################
    @transition(
        field=status,
        source=[
            PhaseStatuses.READY_TO_BEGIN,
        ],
        target=PhaseStatuses.IN_PROGRESS,
        conditions=[_job_is_open],
    )
    def to_in_progress(self, user=None):
        log_system_activity(
            self,
            self.MOVED_TO + PhaseStatuses.CHOICES[PhaseStatuses.IN_PROGRESS][1],
            author=user,
        )
        self.actual_start_date = timezone.now()
        # lets make sure our parent job is in progress now! A job can still be
        # in Scoping Complete if Pending Start was skipped; leaving it there
        # meant it could never auto-complete.
        if self.job.status in (JobStatuses.SCOPING_COMPLETE, JobStatuses.PENDING_START):
            if self.job.can_to_in_progress():
                self.job.to_in_progress()
                self.job.save()
        self.fire_status_notification(PhaseStatuses.IN_PROGRESS)

    def can_proceed_to_in_progress(self):
        return can_proceed(self.to_in_progress)

    def can_to_in_progress(self, notify_request=None):
        _can_proceed = True
        # Do logic checks

        # Do general check
        can_proceed_result = can_proceed(self.to_in_progress)
        if not can_proceed_result:
            if notify_request:
                messages.add_message(notify_request, messages.ERROR, self.INVALID_STATE)
            _can_proceed = False
        return _can_proceed

    #####################
    ## PENDING_TQA
    #####################
    @transition(
        field=status,
        source=[PhaseStatuses.IN_PROGRESS, PhaseStatuses.QA_TECH_AUTHOR_UPDATES],
        target=PhaseStatuses.PENDING_TQA,
        conditions=[_job_is_open, _needs_qa],
    )
    def to_pending_tech_qa(self, user=None):
        log_system_activity(
            self,
            self.MOVED_TO + PhaseStatuses.CHOICES[PhaseStatuses.PENDING_TQA][1],
            author=user,
        )
        self.actual_sent_to_tqa_date = timezone.now()
        self.fire_status_notification(PhaseStatuses.PENDING_TQA)

    def can_proceed_to_pending_tech_qa(self):
        return can_proceed(self.to_pending_tech_qa)

    def can_to_pending_tech_qa(self, notify_request=None):
        _can_proceed = True
        if self._qa_not_tracked(notify_request):
            return False
        # Do logic checks
        if self.feedback_scope_correct is None:
            if notify_request:
                messages.add_message(
                    notify_request,
                    messages.ERROR,
                    "Please report if the scope was correct",
                )
            _can_proceed = False

        if self.feedback_scope_correct is False:
            # Check if there's any feedback since they've flagged it as wrong...
            if not self.feedback_scope():
                if notify_request:
                    messages.add_message(
                        notify_request,
                        messages.ERROR,
                        "Scope was incorrect but no feedback provided",
                    )
                _can_proceed = False

        if self.should_do_qa():
            if not self.linkDeliverable:
                if notify_request:
                    messages.add_message(
                        notify_request, messages.ERROR, "Missing deliverable link"
                    )
                _can_proceed = False

            if not self.linkTechData:
                if notify_request:
                    messages.add_message(
                        notify_request, messages.ERROR, "Missing technical data link"
                    )
                _can_proceed = False

            if not self.linkReportData:
                if notify_request:
                    messages.add_message(
                        notify_request, messages.ERROR, "Missing report data link"
                    )
                _can_proceed = False
        else:
            if not self.linkDeliverable and notify_request:
                messages.add_message(
                    notify_request,
                    messages.INFO,
                    "Missing deliverable link. Is this intentional?",
                )

            if not self.linkTechData and notify_request:
                messages.add_message(
                    notify_request,
                    messages.INFO,
                    "Missing technical data link. Is this intentional?",
                )

            if not self.linkReportData and notify_request:
                messages.add_message(
                    notify_request,
                    messages.INFO,
                    "Missing report data link. Is this intentional?",
                )

        # Do general check
        can_proceed_result = can_proceed(self.to_pending_tech_qa)
        if not can_proceed_result:
            if notify_request:
                messages.add_message(notify_request, messages.ERROR, self.INVALID_STATE)
            _can_proceed = False
        return _can_proceed

    #####################
    ## QA_TECH
    #####################
    @transition(
        field=status,
        source=[
            PhaseStatuses.PENDING_TQA,
        ],
        target=PhaseStatuses.QA_TECH,
        conditions=[_job_is_open, _needs_qa],
    )
    def to_tech_qa(self, user=None):
        log_system_activity(
            self,
            self.MOVED_TO + PhaseStatuses.CHOICES[PhaseStatuses.QA_TECH][1],
            author=user,
        )
        self.fire_status_notification(PhaseStatuses.QA_TECH)

    def can_proceed_to_tech_qa(self):
        return can_proceed(self.to_tech_qa)

    def can_to_tech_qa(self, notify_request=None):
        _can_proceed = True
        if self._qa_not_tracked(notify_request):
            return False
        # Do logic checks
        if notify_request:
            if (
                self.techqa_by is None
                or notify_request.user.pk != self.techqa_by.pk
            ):
                # Check if we have tqa perm...
                if notify_request.user.has_perm("can_tqa_jobs", self.job.unit):
                    # Can TQA jobs - don't block but tell them this will update it to them...
                    messages.add_message(
                        notify_request,
                        messages.INFO,
                        "You're not assigned to Tech QA this report. If you continue, it will be assigned to you.",
                    )
                else:
                    messages.add_message(
                        notify_request,
                        messages.ERROR,
                        "You're not assigned to Tech QA this report.",
                    )
                    _can_proceed = False

        # Do general check
        can_proceed_result = can_proceed(self.to_tech_qa)
        if not can_proceed_result:
            if notify_request:
                messages.add_message(notify_request, messages.ERROR, self.INVALID_STATE)
            _can_proceed = False
        return _can_proceed

    # QA_TECH_AUTHOR_UPDATES
    @transition(
        field=status,
        source=[
            PhaseStatuses.QA_TECH,
        ],
        target=PhaseStatuses.QA_TECH_AUTHOR_UPDATES,
        conditions=[_job_is_open, _needs_qa],
    )
    def to_tech_qa_updates(self, user=None):
        log_system_activity(
            self,
            self.MOVED_TO
            + PhaseStatuses.CHOICES[PhaseStatuses.QA_TECH_AUTHOR_UPDATES][1],
            author=user,
        )
        self.required_tqa_updates = True
        self.fire_status_notification(PhaseStatuses.QA_TECH_AUTHOR_UPDATES)

    def can_proceed_to_tech_qa_updates(self):
        return can_proceed(self.to_tech_qa_updates)

    def can_to_tech_qa_updates(self, notify_request=None, user=None):
        _can_proceed = True
        if self._qa_not_tracked(notify_request):
            return False
        user = _acting_user(notify_request, user)
        # Do logic checks
        if not self.techqa_by:
            if notify_request:
                messages.add_message(
                    notify_request, messages.ERROR, "No one assigned to Tech QA."
                )
            _can_proceed = False
        else:
            # Check if we're the person...
            if user is not None and user != self.techqa_by:
                if notify_request:
                    # We're not the person doing the TQA!
                    messages.add_message(
                        notify_request, messages.ERROR, "Not assigned to Tech QA."
                    )
                _can_proceed = False

        # Do general check
        can_proceed_result = can_proceed(self.to_tech_qa_updates)
        if not can_proceed_result:
            if notify_request:
                messages.add_message(notify_request, messages.ERROR, self.INVALID_STATE)
            _can_proceed = False
        return _can_proceed

    #####################
    ## PENDING_PQA
    #####################
    @transition(
        field=status,
        source=[PhaseStatuses.QA_TECH, PhaseStatuses.QA_PRES_AUTHOR_UPDATES],
        target=PhaseStatuses.PENDING_PQA,
        conditions=[_job_is_open, _needs_qa],
    )
    def to_pending_pres_qa(self, user=None):
        log_system_activity(
            self,
            self.MOVED_TO + PhaseStatuses.CHOICES[PhaseStatuses.PENDING_PQA][1],
            author=user,
        )
        self.actual_sent_to_pqa_date = timezone.now()
        self.fire_status_notification(PhaseStatuses.PENDING_PQA)

    def can_proceed_to_pending_pres_qa(self):
        return can_proceed(self.to_pending_pres_qa)

    def can_to_pending_pres_qa(self, notify_request=None):
        _can_proceed = True
        if self._qa_not_tracked(notify_request):
            return False
        # Do logic checks
        # Lets check feedback/ratings have been left!
        if not self.feedback_techqa():
            if notify_request:
                messages.add_message(
                    notify_request, messages.ERROR, "No Tech QA feedback has been left"
                )
            _can_proceed = False

        # Make sure a rating has been left
        if self.techqa_report_rating == None:
            if notify_request:
                messages.add_message(
                    notify_request, messages.ERROR, "No Tech QA rating has been left"
                )
            _can_proceed = False

        # Do general check
        can_proceed_result = can_proceed(self.to_pending_pres_qa)
        if not can_proceed_result:
            if notify_request:
                messages.add_message(notify_request, messages.ERROR, self.INVALID_STATE)
            _can_proceed = False
        return _can_proceed

    #####################
    ## QA_PRES
    #####################
    @transition(
        field=status,
        source=[
            PhaseStatuses.PENDING_PQA,
        ],
        target=PhaseStatuses.QA_PRES,
        conditions=[_job_is_open, _needs_qa],
    )
    def to_pres_qa(self, user=None):
        log_system_activity(
            self,
            self.MOVED_TO + PhaseStatuses.CHOICES[PhaseStatuses.QA_PRES][1],
            author=user,
        )
        self.fire_status_notification(PhaseStatuses.QA_PRES)

    def can_proceed_to_pres_qa(self):
        return can_proceed(self.to_pres_qa)

    def can_to_pres_qa(self, notify_request=None):
        _can_proceed = True
        if self._qa_not_tracked(notify_request):
            return False
        # Do logic checks
        if notify_request:
            if (
                self.presqa_by is None
                or notify_request.user.pk != self.presqa_by.pk
            ):
                # Check if we have tqa perm...
                if notify_request.user.has_perm("can_pqa_jobs", self.job.unit):
                    # Can TQA jobs - don't block but tell them this will update it to them...
                    messages.add_message(
                        notify_request,
                        messages.INFO,
                        "You're not assigned to Pres QA this report. If you continue, it will be assigned to you.",
                    )
                else:
                    messages.add_message(
                        notify_request,
                        messages.ERROR,
                        "You're not assigned to Pres QA this report.",
                    )
                    _can_proceed = False

        # Do general check
        can_proceed_result = can_proceed(self.to_pres_qa)
        if not can_proceed_result:
            if notify_request:
                messages.add_message(notify_request, messages.ERROR, self.INVALID_STATE)
            _can_proceed = False
        return _can_proceed

    #####################
    ## QA_PRES_AUTHOR_UPDATES
    #####################
    @transition(
        field=status,
        source=[
            PhaseStatuses.QA_PRES,
        ],
        target=PhaseStatuses.QA_PRES_AUTHOR_UPDATES,
        conditions=[_job_is_open, _needs_qa],
    )
    def to_pres_qa_updates(self, user=None):
        log_system_activity(
            self,
            self.MOVED_TO
            + PhaseStatuses.CHOICES[PhaseStatuses.QA_PRES_AUTHOR_UPDATES][1],
            author=user,
        )
        self.required_pqa_updates = True
        self.fire_status_notification(PhaseStatuses.QA_PRES_AUTHOR_UPDATES)

    def can_proceed_to_pres_qa_updates(self):
        return can_proceed(self.to_pres_qa_updates)

    def can_to_pres_qa_updates(self, notify_request=None, user=None):
        _can_proceed = True
        if self._qa_not_tracked(notify_request):
            return False
        user = _acting_user(notify_request, user)
        # Do logic checks
        if not self.presqa_by:
            if notify_request:
                messages.add_message(
                    notify_request, messages.ERROR, "No one assigned to Pres QA."
                )
            _can_proceed = False
        else:
            # Check if we're the person...
            if user is not None and user != self.presqa_by:
                # We're not the person doing the TQA!
                if notify_request:
                    messages.add_message(
                        notify_request, messages.ERROR, "Not assigned to Pres QA."
                    )
                _can_proceed = False

        # Do general check
        can_proceed_result = can_proceed(self.to_pres_qa_updates)
        if not can_proceed_result:
            if notify_request:
                messages.add_message(notify_request, messages.ERROR, self.INVALID_STATE)
            _can_proceed = False
        return _can_proceed

    #####################
    ## COMPLETED
    #####################
    @transition(
        field=status,
        # Any QA status too, for a phase that doesn't need QA but ended up in
        # it (see _qa_done_or_not_needed) — completing is its way out.
        source=[PhaseStatuses.IN_PROGRESS] + PhaseStatuses.QA_STATUSES,
        target=PhaseStatuses.COMPLETED,
        conditions=[_job_is_open, _qa_done_or_not_needed],
    )
    def to_completed(self, user=None):
        log_system_activity(
            self,
            self.MOVED_TO + PhaseStatuses.CHOICES[PhaseStatuses.COMPLETED][1],
            author=user,
        )
        self.actual_completed_date = timezone.now()
        self.fire_status_notification(PhaseStatuses.COMPLETED)

    def can_proceed_to_completed(self):
        if self.should_do_qa() and self.status <= PhaseStatuses.QA_TECH:
            return False
        return can_proceed(self.to_completed)

    def can_to_completed(self, notify_request=None):
        _can_proceed = True
        # Do logic checks
        if self.should_do_qa():
            if self.status <= PhaseStatuses.QA_TECH:
                if notify_request:
                    messages.add_message(
                        notify_request,
                        messages.ERROR,
                        "More than one report expected - must go through QA",
                    )
                _can_proceed = False

            if not self.presqa_by:
                if notify_request:
                    messages.add_message(
                        notify_request, messages.ERROR, "No one assigned to Pres QA."
                    )
                _can_proceed = False

            # Lets check feedback/ratings have been left!
            if not self.feedback_presqa():
                if notify_request:
                    messages.add_message(
                        notify_request,
                        messages.ERROR,
                        "No Pres QA feedback has been left",
                    )
                _can_proceed = False

            if self.presqa_report_rating == None:
                if notify_request:
                    messages.add_message(
                        notify_request,
                        messages.ERROR,
                        "No Pres QA rating has been left",
                    )
                _can_proceed = False

        else:
            # No reports - display a warning
            if notify_request:
                messages.add_message(
                    notify_request,
                    messages.INFO,
                    "Are you sure there is no report? This bypasses QA!",
                )

        # Do general check
        can_proceed_result = can_proceed(self.to_completed)
        if not can_proceed_result:
            if notify_request:
                messages.add_message(notify_request, messages.ERROR, self.INVALID_STATE)
            _can_proceed = False
        return _can_proceed

    #####################
    ## DELIVERED
    #####################
    @transition(
        field=status,
        source=PhaseStatuses.COMPLETED,
        target=PhaseStatuses.DELIVERED,
        conditions=[_job_is_open],
    )
    def to_delivered(self, user=None):
        log_system_activity(
            self,
            self.MOVED_TO + PhaseStatuses.CHOICES[PhaseStatuses.DELIVERED][1],
            author=user,
        )
        self.actual_delivery_date = timezone.now()

        # Ok, check if all phases have completed...
        if self.job.all_phases_finished(exclude_phase=self):
            if self.job.can_to_complete(exclude_phase=self):
                self.job.to_complete()
                self.job.save()
        self.fire_status_notification(PhaseStatuses.DELIVERED)

    def can_proceed_to_delivered(self):
        if not self.should_do_qa():
            return can_proceed(self.to_delivered)
        else:
            if self.status == PhaseStatuses.COMPLETED:
                return can_proceed(self.to_delivered)
            else:
                return False

    def can_to_delivered(self, notify_request=None):
        _can_proceed = True
        # Do logic checks
        if notify_request:
            messages.add_message(
                notify_request,
                messages.INFO,
                "Are you sure all deliverables have been submitted to the client?",
            )

        # Do general check
        can_proceed_result = can_proceed(self.to_delivered)
        if not can_proceed_result:
            if notify_request:
                messages.add_message(notify_request, messages.ERROR, self.INVALID_STATE)
            _can_proceed = False
        return _can_proceed

    #####################
    ## REOPEN (COMPLETED / DELIVERED -> IN_PROGRESS)
    #####################
    @transition(
        field=status,
        source=PhaseStatuses.REOPENABLE_STATUSES,
        target=PhaseStatuses.IN_PROGRESS,
        conditions=[_job_is_open],
    )
    def to_reopen(self, user=None, reason=""):
        """Bring finished work back to In Progress (e.g. late fixes).

        If the parent job had completed, it goes back to In Progress too so the
        phase reappears on the dashboard and QA/delivery queues. Both moves are
        recorded as workflow status changes with the reason given.
        """
        log_system_activity(
            self,
            "Reopened: moved from {} to {}. Reason: {}".format(
                self.get_status_display(),
                PhaseStatuses.CHOICES[PhaseStatuses.IN_PROGRESS][1],
                reason or "none given",
            ),
            author=user,
            category=AuditCategory.WORKFLOW,
            verb=AuditVerb.STATUS_CHANGE,
        )
        if self.job.status == JobStatuses.COMPLETED:
            self.job.to_reopen_for_phase(self, user=user, reason=reason)
            self.job.save()
        self.fire_status_notification(PhaseStatuses.IN_PROGRESS)

    def can_proceed_to_reopen(self):
        return can_proceed(self.to_reopen)

    def can_to_reopen(self, notify_request=None):
        _can_proceed = True
        if notify_request and self.job.status == JobStatuses.COMPLETED:
            messages.add_message(
                notify_request,
                messages.INFO,
                "The job is Completed, so it will go back to In Progress too.",
            )
        can_proceed_result = can_proceed(self.to_reopen)
        if not can_proceed_result:
            if notify_request:
                messages.add_message(notify_request, messages.ERROR, self.INVALID_STATE)
            _can_proceed = False
        return _can_proceed

    #####################
    ## REINSTATE (CANCELLED -> DRAFT)
    #####################
    @transition(field=status, source=PhaseStatuses.CANCELLED, target=PhaseStatuses.DRAFT)
    def to_reinstate(self, user=None, reason=""):
        """Bring a cancelled phase back as Draft. Its bookings were removed when
        it was cancelled, so it needs scheduling again (see :meth:`reinstate`,
        which moves it on to Pending Scheduling when the job is ready)."""
        log_system_activity(
            self,
            "Reinstated: moved from {} to {}. Reason: {}".format(
                PhaseStatuses.CHOICES[PhaseStatuses.CANCELLED][1],
                PhaseStatuses.CHOICES[PhaseStatuses.DRAFT][1],
                reason or "none given",
            ),
            author=user,
            category=AuditCategory.WORKFLOW,
            verb=AuditVerb.STATUS_CHANGE,
        )
        self.cancellation_date = None
        self.cancelled_with_job = False
        self.fire_status_notification(PhaseStatuses.DRAFT)

    def can_proceed_to_reinstate(self):
        return can_proceed(self.to_reinstate)

    def can_to_reinstate(self, notify_request=None):
        _can_proceed = True
        if self.job.status in JobStatuses.CLOSED_STATUSES:
            if notify_request:
                messages.add_message(
                    notify_request,
                    messages.ERROR,
                    "The job is {}: reinstate the job instead.".format(
                        self.job.get_status_display()
                    ),
                )
            _can_proceed = False
        elif notify_request:
            messages.add_message(
                notify_request,
                messages.INFO,
                "The phase's bookings were removed when it was cancelled, so it "
                "will need scheduling again.",
            )
        if not can_proceed(self.to_reinstate):
            if notify_request:
                messages.add_message(notify_request, messages.ERROR, self.INVALID_STATE)
            _can_proceed = False
        return _can_proceed

    def reinstate(self, user=None, reason=""):
        """Reinstate this cancelled phase and save it. If the job's scope is
        already signed off, it goes straight on to Pending Scheduling."""
        self.to_reinstate(user=user, reason=reason)
        self.save()
        if self.job.status not in JobStatuses.SCOPING_STATUSES and self.can_to_pending_sched():
            self.to_pending_sched(user)
            self.save()

    #####################
    ## CANCELLED
    #####################
    @transition(
        field=status, source=OPEN_PHASE_STATUSES, target=PhaseStatuses.CANCELLED
    )
    def to_cancelled(self, user=None):
        log_system_activity(
            self,
            self.MOVED_TO + PhaseStatuses.CHOICES[PhaseStatuses.CANCELLED][1],
            author=user,
        )
        self.cancellation_date = timezone.now()
        # Guard against TimeSlot.delete() auto-reverting the phase to Pending
        # Scheduling while we tear it down (see TimeSlot.delete).
        self._suppress_status_revert = True
        for slot in self.timeslots.all():
            slot.delete()

        self.fire_status_notification(PhaseStatuses.CANCELLED)

    def can_proceed_to_cancelled(self):
        return can_proceed(self.to_cancelled)

    def can_to_cancelled(self, notify_request=None):
        _can_proceed = True
        # Do logic checks

        # Do general check
        can_proceed_result = can_proceed(self.to_cancelled)

        if not can_proceed_result:
            if notify_request:
                messages.add_message(notify_request, messages.ERROR, self.INVALID_STATE)
            _can_proceed = False
        else:
            # Show a warning to the user that any timeslots will be erased
            if notify_request:
                messages.add_message(
                    notify_request,
                    messages.INFO,
                    "Warning - any scheduled timeslots will be deleted!",
                )
        return _can_proceed

    #####################
    ## POSTPONED
    #####################
    @transition(
        field=status, source=OPEN_PHASE_STATUSES, target=PhaseStatuses.POSTPONED
    )
    def to_postponed(self, user=None):
        log_system_activity(
            self,
            self.MOVED_TO + PhaseStatuses.CHOICES[PhaseStatuses.POSTPONED][1],
            author=user,
        )
        # Free the scheduler: a postponed phase should not keep occupying
        # timeslots (which would also be miscounted as confirmed utilisation).
        # Mirrors to_cancelled()/to_deleted().
        self._suppress_status_revert = True
        for slot in self.timeslots.all():
            slot.delete()
        self.fire_status_notification(PhaseStatuses.POSTPONED)

    def can_proceed_to_postponed(self):
        return can_proceed(self.to_postponed)

    def can_to_postponed(self, notify_request=None):
        _can_proceed = True
        # Do logic checks

        # Do general check
        can_proceed_result = can_proceed(self.to_postponed)
        if not can_proceed_result:
            if notify_request:
                messages.add_message(notify_request, messages.ERROR, self.INVALID_STATE)
            _can_proceed = False
        else:
            # Warn the user that postponing frees the schedule (mirrors cancel).
            if notify_request:
                messages.add_message(
                    notify_request,
                    messages.INFO,
                    "Warning - any scheduled timeslots will be deleted!",
                )
        return _can_proceed

    #####################
    ## DELETED
    #####################
    @transition(field=status, source="+", target=PhaseStatuses.DELETED)
    def to_deleted(self, user=None):
        log_system_activity(
            self,
            self.MOVED_TO + PhaseStatuses.CHOICES[PhaseStatuses.DELETED][1],
            author=user,
        )
        # Erase any scheduled timeslots so a deleted phase leaves nothing
        # behind on the scheduler (mirrors to_cancelled()).
        self._suppress_status_revert = True
        for slot in self.timeslots.all():
            slot.delete()
        self.fire_status_notification(PhaseStatuses.DELETED)
        # Tidy up dangling subscriptions/opt-outs for this phase (no FK cascade).
        from notifications.utils import remove_subscriptions_for_entity

        remove_subscriptions_for_entity(self)

    def can_proceed_to_deleted(self):
        return can_proceed(self.to_deleted)

    def can_to_deleted(self, notify_request=None):
        _can_proceed = True
        # Do logic checks

        # Do general check
        can_proceed_result = can_proceed(self.to_deleted)
        if not can_proceed_result:
            if notify_request:
                messages.add_message(notify_request, messages.ERROR, self.INVALID_STATE)
            _can_proceed = False
        return _can_proceed

    #####################
    ## ARCHIVED
    #####################
    @transition(
        field=status,
        source=[
            PhaseStatuses.DELIVERED,
            PhaseStatuses.DELETED,
            PhaseStatuses.CANCELLED,
        ],
        target=PhaseStatuses.ARCHIVED,
    )
    def to_archived(self, user=None):
        log_system_activity(
            self,
            self.MOVED_TO + PhaseStatuses.CHOICES[PhaseStatuses.ARCHIVED][1],
            author=user,
        )
        self.fire_status_notification(PhaseStatuses.ARCHIVED)

    def can_proceed_to_archived(self):
        return can_proceed(self.to_archived)

    def can_to_archived(self, notify_request=None):
        _can_proceed = True
        # Do logic checks

        # Do general check
        can_proceed_result = can_proceed(self.to_archived)
        if not can_proceed_result:
            if notify_request:
                messages.add_message(notify_request, messages.ERROR, self.INVALID_STATE)
            _can_proceed = False
        return _can_proceed
