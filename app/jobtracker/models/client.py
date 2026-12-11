from django.db import models
from django.conf import settings
from chaotica_utils.utils import unique_slug_generator
from django.urls import reverse
from simple_history.models import HistoricalRecords
from django.contrib.contenttypes.fields import GenericRelation
from django.db.models import JSONField
from django.utils import timezone
from datetime import timedelta
from phone_field import PhoneField
from chaotica_utils.models import Note
from chaotica_utils.models.soft_delete import SoftDeleteModel
from constance import config
from decimal import Decimal
from django_bleach.models import BleachField
from django.db.models.functions import Lower
from notifications.utils import AppNotification, send_notifications
from chaotica_utils.views.common import log_system_activity
from notifications.enums import NotificationTypes


class Client(SoftDeleteModel):
    name = models.CharField(
        max_length=255, unique=True, help_text="Legal name of the client"
    )
    slug = models.SlugField(null=False, default="", unique=True)
    is_restricted = models.BooleanField(
        default=False,
        verbose_name="Restricted",
        help_text="Only people involved with this client (its account managers "
        "and the teams of its jobs) or given access to it know it exists.",
    )
    short_name = models.CharField(
        max_length=100,
        blank=True,
        help_text="To be used when referring to this client in documents such as proposals.",
    )
    external_id = models.CharField(
        verbose_name="External ID",
        db_index=True,
        max_length=255,
        blank=True,
        default="",
    )
    hours_in_day = models.DecimalField(
        max_digits=3,
        decimal_places=1,
        default=Decimal(settings.DEFAULT_HOURS_IN_DAY),
        verbose_name="Hours in Day",
        help_text="The number of billable hours in a day",
    )
    specific_requirements = BleachField(
        blank=True,
        null=True,
        help_text="Any special notes, e.g. certain individuals, onboarding required etc",
    )
    specific_reporting_requirements = BleachField(
        blank=True, null=True, help_text="Any special reporting requirements"
    )
    history = HistoricalRecords()
    data = JSONField(verbose_name="Data", null=True, blank=True, default=dict)
    notes = GenericRelation(Note)

    account_managers = models.ManyToManyField(
        settings.AUTH_USER_MODEL,
        related_name="clients_is_am",
        verbose_name="Account Managers",
        limit_choices_to=models.Q(is_active=True),
        blank=True,
    )
    tech_account_managers = models.ManyToManyField(
        settings.AUTH_USER_MODEL,
        related_name="clients_is_tam",
        verbose_name="Technical Account Managers",
        limit_choices_to=models.Q(is_active=True),
        blank=True,
    )

    ### Onboarding settings
    onboarding_required = models.BooleanField(
        "Onboarding Required",
        default=False,
        help_text="Only onboarded users can be scheduled on jobs for this client.",
    )
    onboarding_reoccurring_renewal = models.BooleanField(
        "Reoccurring Renewal Required",
        default=False,
        help_text="Requirements must be refreshed repeatably.",
    )
    onboarding_requirements = models.TextField(
        "Reoccurring Requirements",
        null=True, blank=True,
        help_text="What requirements are there every renewal.",
    )
    onboarding_reqs_renewal = models.IntegerField(
        "Requirements Refresh Every",
        default=0,
        help_text="How many days requirements must be refreshed.",
    )
    onboarding_reqs_reminder_days = models.IntegerField(
        "Reminder Lead",
        default=0,
        help_text="How many days lead should a reminder be sent.",
    )

    class Meta:
        ordering = [Lower("name")]
        permissions = (("assign_account_managers_client", "Assign Account Managers"),)
        # Related access (job.client on a soft-deleted client's jobs) must still
        # resolve, so the unfiltered manager is the base manager.
        base_manager_name = "all_objects"
        default_manager_name = "objects"

    def __str__(self):
        return self.name

    def get_absolute_url(self):
        if not self.slug:
            self.slug = unique_slug_generator(self, self.name)
            self.save()
        return reverse("client_detail", kwargs={"slug": self.slug})

    def is_ready_for_jobs(self):
        if self.account_managers.all().count():
            return True
        else:
            # Not ready because no account managers
            return False

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = unique_slug_generator(self, self.name)
        return super().save(*args, **kwargs)
    
    def get_jobs(self):
        return self.jobs.select_related('unit').all()

    def merge(self, client_to_merge):
        # Things to merge:
        # Jobs
        # Contacts
        # Billing Codes
        # FrameworkAgreements
        # Account Managers
        # Technical Account Managers

        ## Jobs
        from jobtracker.models.job import Job
        Job.objects.filter(client=client_to_merge).update(client=self)
        ## Contacts
        Contact.objects.filter(company=client_to_merge).update(company=self)
        ## BillingCode
        from jobtracker.models.financial import BillingCode
        BillingCode.objects.filter(client=client_to_merge).update(client=self)
        ## FrameworkAgreement
        FrameworkAgreement.objects.filter(client=client_to_merge).update(client=self)

        for am in client_to_merge.account_managers.all():
            self.account_managers.add(am)
            self.save()

        for tam in client_to_merge.tech_account_managers.all():
            self.tech_account_managers.add(tam)
            self.save()

        # A restricted client's work stays restricted (merging mustn't lift
        # it without the permission to).
        if client_to_merge.is_restricted and not self.is_restricted:
            self.is_restricted = True
            self.save(update_fields=["is_restricted"])

        # If we have got this far... delete the target user!
        client_to_merge.delete()

        return True


class ClientOnboarding(models.Model):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="onboarded_clients",
    )
    client = models.ForeignKey(
        Client,
        on_delete=models.CASCADE,
        related_name="onboarded_users",
    )
    notes = GenericRelation(Note)

    onboarded = models.DateTimeField(
        "Date Onboarded", null=True, blank=True, help_text="This is the date they are considered onboarded"
    )
    reqs_completed = models.DateTimeField(
        "Requirements Completed", null=True, blank=True, help_text="This is the date reoccurring requirements were last completed"
    )
    offboarded = models.DateTimeField(
        "Date Offboarded", null=True, blank=True, help_text="This is the date they are considered offboarded"
    )

    def status(self):
        now = timezone.now()
        if self.offboarded and self.offboarded < now:
            # Not active if we're past an offboarded date
            return 'offboarded'
        elif self.onboarded and self.onboarded < now:
            # Ok, onboarded is in the past... lets check if we're stale...
            if self.client.onboarding_reoccurring_renewal:
                if self.reqs_completed:
                    renewal_date = self.reqs_completed + timedelta(days=self.client.onboarding_reqs_renewal)
                    if renewal_date < now:
                        # we're stale because we haven't renewed..
                        return 'stale'
                    else:
                        return 'active'
                else:
                    # Reqs required but no renewal date
                    return 'stale'
            else:
                return 'active'
        elif self.onboarded and self.onboarded > now:
            return 'pending'
        else:
            return 'unknown'
    
    @property
    def is_active(self):
        return self.status() == 'active'
    
    @property
    def is_stale(self):
        return self.status() == 'stale'
    
    @property
    def is_offboarded(self):
        return self.status() == 'offboarded'
    
    def days_till_renewal(self):
        now = timezone.now()
        if self.client.onboarding_reoccurring_renewal and self.reqs_completed:
            renewal_date = self.reqs_completed + timedelta(days=self.client.onboarding_reqs_renewal)
            return (renewal_date - now).days
        return 0
    
    def is_due(self):
        now = timezone.now()
        if self.client.onboarding_reoccurring_renewal:
            if self.reqs_completed:
                renewal_date = self.reqs_completed + timedelta(days=self.client.onboarding_reqs_renewal) - timedelta(days=self.client.onboarding_reqs_reminder_days)
                if renewal_date < now:
                    # we're stale because we haven't renewed..
                    return True
            else:
                # Reqs required but no renewal date
                return True
        else:
            return False
        
    def send_reminder(self):
        email_template = "emails/onboarding_reminder.html"
        if self.is_due:
            # check if we should or not...
            days_till_renewal = self.days_till_renewal()
            notification = AppNotification(
                notification_type=NotificationTypes.CLIENT_ONBOARDING_RENEWAL,
                title=f"{self}: Onboarding Requirements Due",
                message=f"Onboarding requirements are due in {days_till_renewal} for {self}. Please check the requirements, complete them and mark it as renewed.",
                email_template=self.email_template,
                link=reverse("view_own_onboarding"),
                entity_type=self.__class__.__name__,
                entity_id=self.pk,
            )
            send_notifications(notification)
            log_system_activity(self, "Sent Onboarding Reminder")

    class Meta:
        ordering = [Lower("client"), "user"]
        constraints = [
            # One active (non-offboarded) onboarding per user+client. Historical
            # offboarded rows are still allowed (BUG-005). The form guard in
            # ClientOnboardingUserForm also covers the future-dated offboard case
            # that a partial DB condition can't express.
            models.UniqueConstraint(
                fields=["user", "client"],
                condition=models.Q(offboarded__isnull=True),
                name="unique_active_onboarding_per_user_client",
            )
        ]


class FrameworkAgreement(models.Model):
    client = models.ForeignKey(
        Client, related_name="framework_agreements", on_delete=models.CASCADE
    )
    name = models.CharField(max_length=200, blank=True)
    start_date = models.DateField("Start Date")
    end_date = models.DateField("End Date", null=True, blank=True)

    total_days = models.IntegerField("Total Days")
    allow_over_allocation = models.BooleanField("Allow Over Allocation", default=True)
    closed = models.BooleanField("Closed", default=False)
    billing_code = models.ForeignKey(
        "BillingCode",
        verbose_name="WBS / Billing Code",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="framework_agreements",
        help_text="Copied onto every job assigned to this framework.",
    )

    class Meta:
        ordering = [Lower("name")]
        unique_together = ["client", "name"]

    # What happens to the previous code on the jobs when the code changes.
    PREVIOUS_CODE_KEEP = "keep"
    PREVIOUS_CODE_CLOSE = "close"
    PREVIOUS_CODE_REPLACE = "replace"
    PREVIOUS_CODE_CHOICES = (
        (PREVIOUS_CODE_CLOSE, "End it yesterday: the new code applies from today"),
        (PREVIOUS_CODE_KEEP, "Leave it on the jobs as well as the new code"),
        (PREVIOUS_CODE_REPLACE, "Take it off the jobs: the new code applies throughout"),
    )

    def apply_billing_code(self, job, user=None, start_date=None):
        """Copy this framework's billing code onto ``job``.

        Adds a :class:`BillingCodeAssignment` (undated, or from
        ``start_date``) unless the job already carries the code. Returns
        True when one was created.
        """
        from .financial import BillingCodeAssignment

        if not self.billing_code_id:
            return False
        if job.billing_code_assignments.filter(code_id=self.billing_code_id).exists():
            return False
        BillingCodeAssignment.objects.create(
            code_id=self.billing_code_id, job=job, created_by=user, start_date=start_date
        )
        return True

    @staticmethod
    def _retire_code(job, code_id, how, today):
        """End (``close``) or remove (``replace``) ``code_id`` on ``job``."""
        from .financial import BillingCodeAssignment

        yesterday = today - timedelta(days=1)
        for assignment in BillingCodeAssignment.objects.filter(job=job, code_id=code_id):
            if how == FrameworkAgreement.PREVIOUS_CODE_REPLACE or (
                assignment.start_date and assignment.start_date > yesterday
            ):
                assignment.delete()
            elif assignment.end_date is None or assignment.end_date > yesterday:
                assignment.end_date = yesterday
                assignment.save()

    def apply_billing_code_to_jobs(
        self, user=None, previous_code_id=None, previous=PREVIOUS_CODE_KEEP, can_update=None
    ):
        """Copy the billing code onto every live job on this framework.

        Lost, deleted and archived jobs are left alone, as are jobs
        ``can_update(job)`` refuses. When the code replaces
        ``previous_code_id``, ``previous`` says what happens to that code on
        the jobs (see ``PREVIOUS_CODE_CHOICES``); when it's closed, the new
        code starts today. Returns ``(jobs_changed, jobs_skipped)``.
        """
        from ..enums import JobStatuses

        today = timezone.localdate()
        retire = bool(previous_code_id) and previous != self.PREVIOUS_CODE_KEEP
        start = today if retire and previous == self.PREVIOUS_CODE_CLOSE else None
        changed = skipped = 0
        for job in self.associated_jobs.exclude(status__in=JobStatuses.CLOSED_STATUSES):
            if can_update is not None and not can_update(job):
                skipped += 1
                continue
            touched = False
            if retire and job.billing_code_assignments.filter(code_id=previous_code_id).exists():
                self._retire_code(job, previous_code_id, previous, today)
                touched = True
            if self.apply_billing_code(job, user, start_date=start):
                touched = True
            changed += touched
        return changed, skipped

    @staticmethod
    def open_q(on_date=None):
        """Q for frameworks that can take new jobs: not closed and not ended."""
        on_date = on_date or timezone.localdate()
        return models.Q(closed=False) & (
            models.Q(end_date__isnull=True) | models.Q(end_date__gte=on_date)
        )

    def get_absolute_url(self):
        return reverse(
            "client_framework_detail",
            kwargs={"client_slug": self.client.slug, "pk": self.pk},
        )

    def __str__(self):
        return "{} ({}-{})".format(self.name, self.start_date, self.end_date)

    def _get_framework_slots(self):
        """Get all timeslots for jobs in this framework."""
        from ..models import TimeSlot
        return TimeSlot.objects.filter(phase__job__associated_framework=self)

    def get_hours_in_day(self):
        return self.client.hours_in_day

    def _slots_to_days(self, slots):
        total = Decimal()
        for slot in slots:
            total += slot.get_business_hours()
        hours_in_day = self.get_hours_in_day()
        return round(total / hours_in_day, 1) if hours_in_day else 0

    def days_used(self):
        """Days from timeslots that have already passed."""
        return self._slots_to_days(
            self._get_framework_slots().filter(end__lt=timezone.now())
        )

    def days_scheduled(self):
        """Days from timeslots in the future."""
        return self._slots_to_days(
            self._get_framework_slots().filter(start__gte=timezone.now())
        )

    def days_available(self):
        """Remaining unallocated days."""
        return self.total_days - self.days_used() - self.days_scheduled()

    def days_remaining(self):
        return self.days_available()

    def days_allocated(self):
        return self._slots_to_days(self._get_framework_slots())

    def perc_allocated(self):
        if self.total_days:
            return round((self.days_allocated() / self.total_days) * 100, 2)
        else:
            return 0

    def is_over_allocated(self):
        return self.days_allocated() > self.total_days

    @classmethod
    def bulk_compute_days(cls, frameworks):
        """Fetch all timeslots for multiple frameworks in one query and
        attach _days_allocated, _perc_allocated, _is_over_allocated to each."""
        if not frameworks:
            return
        from ..models import TimeSlot

        fw_by_id = {fw.pk: fw for fw in frameworks}
        slots = (
            TimeSlot.objects.filter(
                phase__job__associated_framework__in=fw_by_id.keys()
            )
            .select_related('phase__job')
            .prefetch_related('user__unit_memberships__unit')
        )

        # Accumulate hours per framework
        hours_by_fw = {pk: Decimal() for pk in fw_by_id}
        for slot in slots:
            fw_id = slot.phase.job.associated_framework_id
            if fw_id in hours_by_fw:
                hours_by_fw[fw_id] += slot.get_business_hours()

        for pk, fw in fw_by_id.items():
            hours_in_day = fw.get_hours_in_day()
            days = round(hours_by_fw[pk] / hours_in_day, 1) if hours_in_day else 0
            fw.computed_days_allocated = days
            fw.computed_perc_allocated = round((days / fw.total_days) * 100, 2) if fw.total_days else 0
            fw.computed_is_over_allocated = days > fw.total_days


class Contact(models.Model):
    salutation = models.CharField(max_length=10, blank=True)
    first_name = models.CharField(max_length=200, blank=True)
    last_name = models.CharField(max_length=200, blank=True)
    jobtitle = models.CharField(max_length=200, blank=True)
    department = models.CharField(max_length=200, blank=True)
    phone = PhoneField(max_length=200, blank=True)
    mobile = PhoneField(max_length=200, blank=True)
    email = models.EmailField(blank=True)
    company = models.ForeignKey(
        Client, null=True, blank=True, related_name="contacts", on_delete=models.CASCADE
    )

    def __str__(self):
        res = "{} {} {}, {}, {}\n{}".format(
            self.salutation,
            self.first_name,
            self.last_name,
            self.jobtitle,
            self.company,
            self.email,
        )
        if self.phone:
            res += ", Phone: {}".format(self.phone)
        if self.mobile:
            res += ", Mobile: {}".format(self.mobile)
        return res

    def get_full_name(self):
        return "{} {}".format(self.first_name, self.last_name)


class Address(models.Model):
    street = models.CharField(max_length=250)
    city = models.CharField(max_length=250)
    county = models.CharField(max_length=250, blank=True)
    postcode = models.CharField(max_length=25)
    country = models.CharField(max_length=50)
    history = HistoricalRecords()
    data = JSONField(verbose_name="Data", null=True, blank=True, default=dict)

    def __unicode__(self):
        return "%s, %s, %s" % (self.street, self.city, self.country)

    class Meta:
        verbose_name_plural = "Addresses"

    def get_full_address(self):
        return "{street}\n{city}\n{county}{postcode}\n{country}".format(
            street=self.street,
            city=self.city,
            county=self.county + "\n" if self.county else "",
            postcode=self.postcode,
            country=self.country,
        )