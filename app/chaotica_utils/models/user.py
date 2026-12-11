from decimal import Decimal
from django.db import models
from django.db.models import Q, Count, Avg
from django.db.models.functions import Lower
from django.contrib.auth.models import AbstractUser, Permission
from django.templatetags.static import static
import uuid, os, pytz, json
from email.utils import parseaddr
import time as t
from ..enums import GlobalRoles, LeaveRequestTypes, UpcomingAvailabilityRanges
from ..utils import calculate_percentage
from .user_manager import CustomUserManager
from .models import Note, Language
from .leave import LeaveRequest
from django.conf import settings
from django.urls import reverse
from django.contrib.auth import get_user_model
from guardian.shortcuts import assign_perm
import django.contrib.auth
from guardian.shortcuts import get_objects_for_user
from django.utils import timezone
from datetime import timedelta, date, datetime, time
from dateutil.relativedelta import relativedelta
from phonenumber_field.modelfields import PhoneNumberField
from django_countries.fields import CountryField
from jobtracker.enums import UserSkillRatings, PhaseStatuses
from constance import config
from django.template.loader import render_to_string
import django.core.mail
from geopy.geocoders import Nominatim
from django.db.models.signals import post_save
from django.dispatch import receiver
from ..utils import get_sentinel_user
import logging

logger = logging.getLogger(__name__)


class Group(django.contrib.auth.models.Group):

    class Meta:
        proxy = True

    def getGlobalRoleINT(self):
        # If we're a global role group... return the int value
        for role in GlobalRoles.CHOICES:
            name_to_check = settings.GLOBAL_GROUP_PREFIX + role[1]
            if self.name == name_to_check:
                return role[0]
        return None

    def role_bs_colour(self):
        val = self.getGlobalRoleINT()
        if val != None:
            return GlobalRoles.BS_COLOURS[val][1]
        else:
            return ""

    def sync_global_permissions(self, log_missing=True):
        """Reset this global-role group's perms to GlobalRoles.PERMISSIONS.

        A codename that doesn't exist is skipped and logged as an error (a
        typo here silently drops the grant). ``log_missing=False`` is for the
        post_migrate bootstrap, where later apps' perms don't exist yet."""
        for global_role in GlobalRoles.CHOICES:
            if self.name == settings.GLOBAL_GROUP_PREFIX + global_role[1]:
                # Ok, we match a global role..
                self.permissions.clear()
                for perm in GlobalRoles.PERMISSIONS[global_role[0]][1]:  # how ugly!
                    try:
                        assign_perm(perm, self, None)
                    except Permission.DoesNotExist:
                        if log_missing:
                            logger.error(
                                "Global role '%s' references unknown permission '%s'",
                                self.name, perm,
                            )
                return True

        # If we reach this; this group isn't matched with a global role in code
        return False


class UserInvitation(models.Model):
    invited_email = models.EmailField(
        verbose_name="Email Address", max_length=255, unique=True
    )
    accepted = models.BooleanField(
        verbose_name="Accepted",
        help_text="Has the invitation been accepted",
        default=False,
    )
    invite_id = models.UUIDField(verbose_name="Invitation ID", default=uuid.uuid4)
    sent = models.DateTimeField(null=True, blank=True)
    invited_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        related_name="users_invited",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
    )

    def is_expired(self):
        return self.expiry_date() <= timezone.now()

    def expiry_date(self):
        expiry_date = self.sent + timedelta(days=config.USER_INVITE_EXPIRY)
        return expiry_date

    def get_absolute_url(self):
        return reverse("signup", kwargs={"invite_id": self.invite_id})

    def send_email(self):
        from ..utils import ext_reverse

        if config.EMAIL_ENABLED:
            ## Email notification
            context = {}
            context["SITE_DOMAIN"] = settings.SITE_DOMAIN
            context["SITE_PROTO"] = settings.SITE_PROTO
            context["title"] = "You're invited to Chaotica"
            context["message"] = (
                "You've been invited to join Chaotica - (Centralised Hub for Assigning Operational Tasks, Interactive Calendaring and Alerts). Follow the link below to accept the invitation and setup your account."
            )
            context["action_link"] = ext_reverse(self.get_absolute_url())

            from notifications.email import send_templated_email

            send_templated_email(
                "emails/user_invite.html", context, [self.invited_email]
            )

            self.sent = timezone.now()
            self.save()


def get_media_profile_file_path(_, filename):
    ext = filename.split(".")[-1]
    filename = "%s.%s" % (uuid.uuid4(), ext)
    return os.path.join(settings.MEDIA_ROOT, "profile_pics", filename)


class User(AbstractUser):
    objects = CustomUserManager()
    # Fields to enforce email as the auth field
    username = None
    email = models.EmailField(
        "Email Address",
        unique=True,
        help_text="This is your authenticated email and can not be changed",
    )
    notification_email = models.EmailField(
        "Notification Email Address",
        blank=True,
        default="",
        help_text="If configured, email notifications go to this address rather than your account address.",
    )
    USERNAME_FIELD = "email"
    EMAIL_FIELD = "email"
    REQUIRED_FIELDS = []

    manager = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET(get_sentinel_user),
        related_name="users_managed",
        null=True,
        blank=True,
    )
    acting_manager = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET(get_sentinel_user),
        related_name="users_acting_managed",
        null=True,
        blank=True,
    )
    pref_timezone = models.CharField(
        verbose_name="Time Zone",
        max_length=255,
        null=True,
        blank=True,
        choices=[(tz, tz) for tz in pytz.common_timezones],
        default="UTC",
        help_text="User's preferred timezone for displaying dates and times",
    )
    job_title = models.CharField(
        verbose_name="Job Title", max_length=255, null=True, blank=True, default=""
    )
    alias = models.CharField(
        verbose_name="Alias/Nickname",
        max_length=255,
        null=True,
        blank=True,
        default="",
        help_text="A nickname or preferred display name for this user",
    )
    city = models.ForeignKey(
        "cities_light.City",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        verbose_name="Location",
        help_text="Select your primary city/location",
    )
    # Removed: location, longitude, latitude fields (coordinates now come from City model)

    country = CountryField(
        default="GB", help_text="Used to determine which holidays apply."
    )
    external_id = models.CharField(
        verbose_name="External ID",
        db_index=True,
        max_length=255,
        null=True,
        blank=True,
        default="",
    )
    phone_number = PhoneNumberField(blank=True)
    show_help = models.BooleanField(
        verbose_name="Show Helpful Tips", help_text="Should help be shown", default=True
    )
    site_theme = models.CharField(
        verbose_name="Site Theme", max_length=20, default="light"
    )
    schedule_feed_id = models.UUIDField(
        verbose_name="Calendar Feed Key", default=uuid.uuid4
    )
    schedule_feed_enabled = models.BooleanField(
        verbose_name="Calendar Feed Enabled",
        help_text="Allow your schedule to be accessed via the calendar feed URL",
        default=False,
    )
    schedule_feed_family_id = models.UUIDField(
        verbose_name="Calendar Feed Family Key", default=uuid.uuid4
    )
    schedule_feed_family_enabled = models.BooleanField(
        verbose_name="Family Calendar Feed Enabled",
        help_text="Allow your family-friendly schedule to be accessed via the calendar feed URL",
        default=False,
    )
    scheduler_default_filter = models.TextField(
        verbose_name="Default Scheduler Filter",
        help_text="Saved query string for the user's default scheduler view",
        blank=True,
        default="",
    )
    groups = models.ManyToManyField(
        Group,
        verbose_name="groups",
        blank=True,
        help_text="The groups this user belongs to. A user will "
        "get all permissions granted to each of "
        "their groups.",
        related_name="user_set",
        related_query_name="user",
    )
    languages = models.ManyToManyField(Language, verbose_name="Languages", blank=True)
    profile_image = models.ImageField(
        blank=True,
        upload_to=get_media_profile_file_path,
    )
    contracted_leave = models.IntegerField(
        verbose_name="Contracted Leave",
        default=25,
        help_text="Days leave you are entitled to",
    )
    carry_over_leave = models.DecimalField(
        verbose_name="Leave Carried Over",
        max_digits=5,
        decimal_places=2,
        default=0,
        help_text=(
            "Days carried into the leave year shown in Carry-over Leave Year. With "
            "automatic rollover on, later years carry over unused leave by themselves."
        ),
    )
    leave_carry_over_year = models.DateField(
        verbose_name="Carry-over Leave Year",
        null=True,
        blank=True,
        help_text=(
            "Start of the leave year the carried-over days apply to. Reset to the "
            "current leave year whenever the carry-over or renewal date is changed."
        ),
    )
    contracted_leave_renewal = models.DateField(
        verbose_name="Leave Renewal Date",
        default=date(day=1, month=9, year=2023),
        help_text="Date leave is reset",
    )

    profile_last_updated = models.DateField(
        verbose_name="Profile Last Updated", blank=True, null=True
    )

    class Meta:
        ordering = [Lower("last_name"), Lower("first_name")]
        permissions = (
            ("manage_user", "Can manage the user"),
            ("manage_leave", "Manage leave"),
            ("impersonate_users", "Can impersonate other users"),
            ("manage_site_settings", "Can change site settings"),
            ("view_activity_logs", "Can review the activity logs"),
        )

    def merge(self, user_to_merge):
        # Things to merge:
        # Timeslots
        # Leave
        # Job, Phase assignments
        # Org Unit memberships/roles
        # Qualifications

        ## Notes
        Note.objects.filter(author=user_to_merge).update(author=self)
        ## Manager
        User.objects.filter(manager=user_to_merge).update(manager=self)
        User.objects.filter(acting_manager=user_to_merge).update(acting_manager=self)
        ## UserCost
        UserCost.objects.filter(user=user_to_merge).update(user=self)
        ## Leave
        LeaveRequest.objects.filter(user=user_to_merge).update(user=self)
        LeaveRequest.objects.filter(authorised_by=user_to_merge).update(
            authorised_by=self
        )
        LeaveRequest.objects.filter(declined_by=user_to_merge).update(declined_by=self)
        ## Client
        from jobtracker.models.client import Client, ClientOnboarding

        for obj in Client.objects.filter(account_managers__in=[user_to_merge]):
            obj.account_managers.remove(user_to_merge)
            obj.account_managers.add(self)
            obj.save()
        for obj in Client.objects.filter(tech_account_managers__in=[user_to_merge]):
            obj.tech_account_managers.remove(user_to_merge)
            obj.tech_account_managers.add(self)
            obj.save()
        for obj in ClientOnboarding.objects.filter(user=user_to_merge):
            obj.user = self
            obj.save()
        ## Feedback
        from jobtracker.models.common import Feedback

        Feedback.objects.filter(author=user_to_merge).update(author=self)
        ## Job
        from jobtracker.models.job import Job

        Job.objects.filter(created_by=user_to_merge).update(created_by=self)
        Job.objects.filter(account_manager=user_to_merge).update(account_manager=self)
        Job.objects.filter(dep_account_manager=user_to_merge).update(
            dep_account_manager=self
        )
        for obj in Job.objects.filter(scoped_by__in=[user_to_merge]):
            obj.scoped_by.remove(user_to_merge)
            obj.scoped_by.add(self)
            obj.save()
        Job.objects.filter(scoped_signed_off_by=user_to_merge).update(
            scoped_signed_off_by=self
        )
        Job.objects.filter(created_by=user_to_merge).update(created_by=self)
        ## JobSupportTeamRole
        from jobtracker.models.job import JobSupportTeamRole

        JobSupportTeamRole.objects.filter(user=user_to_merge).update(user=self)
        ## JobSupportTeamRole
        from jobtracker.models.orgunit import (
            OrganisationalUnit,
            OrganisationalUnitMember,
        )

        for unit in OrganisationalUnit.objects.filter(leads=user_to_merge):
            unit.leads.remove(user_to_merge)
            unit.leads.add(self)
        OrganisationalUnitMember.objects.filter(member=user_to_merge).update(
            member=self
        )
        OrganisationalUnitMember.objects.filter(inviter=user_to_merge).update(
            inviter=self
        )
        ## Phase
        from jobtracker.models.phase import Phase

        Phase.objects.filter(report_author=user_to_merge).update(report_author=self)
        Phase.objects.filter(project_lead=user_to_merge).update(project_lead=self)
        Phase.objects.filter(techqa_by=user_to_merge).update(techqa_by=self)
        Phase.objects.filter(presqa_by=user_to_merge).update(presqa_by=self)
        Phase.objects.filter(last_modified_by=user_to_merge).update(
            last_modified_by=self
        )
        ## Project
        from jobtracker.models.project import Project

        Project.objects.filter(created_by=user_to_merge).update(created_by=self)
        Project.objects.filter(primary_poc=user_to_merge).update(primary_poc=self)
        ## QualificationRecord
        from jobtracker.models.qualification import QualificationRecord

        QualificationRecord.objects.filter(user=user_to_merge).update(user=self)
        ## Service
        from jobtracker.models.service import Service

        for obj in Service.objects.filter(owners__in=[user_to_merge]):
            obj.owners.remove(user_to_merge)
            obj.owners.add(self)
            obj.save()
        ## TimeSlot
        from jobtracker.models.timeslot import TimeSlot

        TimeSlot.objects.filter(user=user_to_merge).update(user=self)

        # If we have got this far... delete the target user!
        user_to_merge.delete()

        return True

    def email_address(self):
        if self.notification_email and parseaddr(self.notification_email)[1]:
            return self.notification_email
        elif self.email and parseaddr(self.email)[1]:
            return self.email
        else:
            return None

    def update_latlong(self):
        # Coordinates now come from the City model via city.longitude/latitude
        # This method is kept for backward compatibility but no longer geocodes
        pass

    def skills_last_updated(self):
        if self.skills.all().count():
            return self.skills.order_by("-last_updated_on").first().last_updated_on
        else:
            return None

    def can_scope(self):
        from jobtracker.models.orgunit import OrganisationalUnit

        return get_objects_for_user(self, "can_scope_jobs", OrganisationalUnit)

    def can_signoff_scope(self):
        from jobtracker.models.orgunit import OrganisationalUnit

        return get_objects_for_user(self, "can_signoff_scopes", OrganisationalUnit)

    def can_tqa(self):
        from jobtracker.models.orgunit import OrganisationalUnit

        return get_objects_for_user(self, "can_tqa_jobs", OrganisationalUnit)

    def can_pqa(self):
        from jobtracker.models.orgunit import OrganisationalUnit

        return get_objects_for_user(self, "can_pqa_jobs", OrganisationalUnit)

    def can_deliver(self):
        from jobtracker.models.orgunit import OrganisationalUnit

        return get_objects_for_user(self, "can_deliver_job", OrganisationalUnit)

    def _get_last_leave_renewal_date(self):
        from ..utils.leave import leave_year_bounds

        return leave_year_bounds(self)[0]

    def _get_next_leave_renewal_date(self):
        from ..utils.leave import leave_year_bounds

        return leave_year_bounds(self)[1] + timedelta(days=1)

    def leave_balance(self):
        """This leave year's :class:`~chaotica_utils.utils.leave.LeaveBalance`
        (memoised per instance)."""
        if not hasattr(self, "_leave_balance_cache"):
            from ..utils.leave import leave_balance

            self._leave_balance_cache = leave_balance(self)
        return self._leave_balance_cache

    def remaining_leave(self):
        """Days left this leave year, carry-over included, after approved leave."""
        return self.leave_balance().remaining

    def pending_leave(self):
        """Approved leave still to come this leave year."""
        return self.leave_balance().booked

    def used_leave(self):
        """Approved leave already taken this leave year."""
        return self.leave_balance().taken

    def unread_notifications(self):
        return self.notification_set.filter(read=False)

    def get_avatar_url(self):
        if self.profile_image:
            return self.profile_image.url
        else:
            return static("assets/img/team/avatar-rounded.webp")

    def get_absolute_url(self):
        if self.email:
            return reverse("user_profile", kwargs={"email": self.email})
        else:
            return None

    def get_profile_url(self):
        if self.email:
            return reverse("user_profile", kwargs={"email": self.email})
        else:
            return None

    def get_edit_url(self):
        if self.email:
            return reverse("update_profile", kwargs={"email": self.email})
        else:
            return None

    def get_admin_url(self):
        if self.email:
            return reverse(
                "admin:%s_%s_change" % (self._meta.app_label, self._meta.model_name),
                args=[self.id],
            )

    def has_manager(self):
        return self.manager or self.acting_manager

    def get_active_managers(self):
        """Manager and acting manager, leaving out deactivated accounts.

        Empty means "no manager" for leave routing: requests then go to the
        unit leave approvers instead."""
        managers = []
        for m in (self.manager, self.acting_manager):
            if m is not None and m.is_active and m.pk != self.pk and m not in managers:
                managers.append(m)
        return managers

    def can_be_managed_by(self, requesting_user):
        if not requesting_user:
            return False

        # Case 1: Self-management - user can always manage themselves
        if requesting_user.pk == self.pk:
            return True

        # Case 2: Manager relationship check
        # Check if requesting_user is the manager or acting_manager of target_user
        is_manager = hasattr(self, "manager") and self.manager == requesting_user
        is_acting_manager = (
            hasattr(self, "acting_manager") and self.acting_manager == requesting_user
        )

        if is_manager or is_acting_manager:
            return True

        # Case 3: Permission check - user has guardian permission
        if requesting_user.has_perm("chaotica_utils.manage_user"):
            return True

        return False

    def get_table_display_html(self, compressed_view=False):
        context = {}
        context["u"] = self
        context["compressed_view"] = compressed_view
        html = render_to_string("partials/users/user_table_display.html", context)
        return html

    def get_profile_card_html(self):
        context = {}
        context["userProfile"] = self
        html = render_to_string("partials/users/user_profile_card.html", context)
        return html

    def get_reports(self):
        from jobtracker.enums import PhaseStatuses

        return (
            self.phase_where_report_author.prefetch_related(
                "job", "service", "feedback", "project_lead"
            )
            .filter(~Q(status__in=PhaseStatuses.IGNORED_STATUSES))
            .order_by("-actual_sent_to_tqa_date", "-job__id", "-id")
        )

    def get_active_reports(self):
        from jobtracker.enums import PhaseStatuses

        return (
            self.phase_where_report_author.prefetch_related(
                "job", "service", "feedback", "project_lead"
            )
            .filter(status__in=PhaseStatuses.ACTIVE_STATUSES)
            .order_by("-job__id", "-id")
        )

    def get_current_level(self):
        # Fast path: use prefetched data when available
        if hasattr(self, "_current_levels"):
            return self._current_levels[0] if self._current_levels else None
        if self.job_level_history.filter(is_current=True).exists():
            return self.job_level_history.get(is_current=True)
        else:
            return None

    def set_active_status(self, active):
        """Activate or deactivate this account.

        The single source of truth for what "deactivating a user" means, shared
        by the management UI (``user_manage_status``) and the ``/api/v1/`` write
        action so the two can never drift. Deactivation also closes any open team
        and org-unit memberships (mirroring a leaver), and reactivation reopens
        the ones it closed, which is why this lives on the model rather than
        being a bare ``is_active`` flip.

        Returns ``True`` if the account changed state, ``False`` if it was
        already in the requested state (idempotent no-op).
        """
        active = bool(active)
        if active == self.is_active:
            return False

        self.is_active = active
        self.save()

        if not active:
            now = timezone.now()
            self.teams.filter(left_at__isnull=True).update(left_at=now.date())
            self.unit_memberships.filter(left_date__isnull=True).update(
                left_date=now
            )
            # .update() skips OrganisationalUnitMember.save(), so revoke the
            # unit object permissions now rather than at the next daily sync -
            # otherwise re-enabling the account would restore them.
            for membership in self.unit_memberships.select_related("unit"):
                membership.unit.sync_permissions(users=[self.pk])
        else:
            self._reopen_memberships_closed_by_deactivation()

        from ..audit import record_audit
        from .audit import AuditVerb, AuditCategory

        record_audit(
            self,
            AuditVerb.STATUS_CHANGE,
            message="Account {}".format("reactivated" if active else "deactivated"),
            category=AuditCategory.SECURITY,
        )
        return True

    # How far a membership's left_date may sit from the deactivation audit
    # event and still count as closed by it.
    DEACTIVATION_MATCH_WINDOW = timedelta(minutes=5)

    def _reopen_memberships_closed_by_deactivation(self):
        """Undo what deactivation did to memberships, keeping roles.

        Deactivation closes every open membership with one shared ``left_date``
        timestamp, so the rows carrying the latest ``left_date`` are the ones it
        closed (plus team rows that left on that day). Memberships left earlier,
        for any other reason, stay closed. When the deactivation was audited,
        the latest ``left_date`` must also match its time, so reactivating
        someone who had no open memberships doesn't reopen an older leave.
        """
        from django.db.models import Max
        from .audit import AuditEvent, AuditVerb

        closed_at = self.unit_memberships.aggregate(latest=Max("left_date"))["latest"]
        if closed_at is None:
            return
        deactivation = (
            AuditEvent.objects.filter(
                target_content_type__app_label="chaotica_utils",
                target_content_type__model="user",
                target_id=str(self.pk),
                verb=AuditVerb.STATUS_CHANGE,
                message__in=["Account deactivated", "Account disabled"],
            )
            .order_by("-timestamp")
            .first()
        )
        if (
            deactivation is not None
            and abs(deactivation.timestamp - closed_at) > self.DEACTIVATION_MATCH_WINDOW
        ):
            return
        for membership in self.unit_memberships.filter(
            left_date=closed_at
        ).select_related("unit"):
            membership.reopen()
        self.teams.filter(left_at=closed_at.date()).update(left_at=None)

    def get_jobs(self):
        from jobtracker.models import Job

        return Job.objects.jobs_for_user(self).prefetch_related(
            "phases", "client", "unit"
        )

    def get_timeslot_comments(self, start=None, end=None):
        data = []
        today = timezone.now().today()
        start_of_week = today - timedelta(days=today.weekday())
        end_of_week = start_of_week + timedelta(days=6)

        start = start or start_of_week
        end = end or end_of_week

        slots = self.timeslot_comments.filter(end__gte=start, start__lte=end)
        for slot in slots:
            slot_json = slot.get_schedule_json()
            # slot_json["display"] = "background"
            data.append(slot_json)
        return data

    def get_timeslots(self, start=None, end=None, selected_phases=[], viewer=None):
        """This person's bookings as scheduler JSON. With ``viewer`` (someone
        else looking), bookings they may not see the details of are reduced
        to Busy / Unavailable (``SlotDetailVisibility``)."""
        from jobtracker.schedule_history import redact_schedule_json
        from jobtracker.utils import SlotDetailVisibility

        vis = None
        if viewer is not None and viewer.pk != self.pk:
            vis = SlotDetailVisibility(viewer, people=[self.pk])
        data = []
        today = timezone.now().today()
        start_of_week = today - timedelta(days=today.weekday())
        end_of_week = start_of_week + timedelta(days=6)

        start = start or start_of_week
        end = end or end_of_week

        slots = self.timeslots.filter(end__gte=start, start__lte=end).prefetch_related(
            "phase",
            "phase__job",
            "phase__job__unit__category",
            "phase__job__client",
            "project__unit__category",
            "slot_type",
            "rm_inbound__record",
        )
        if vis is not None:
            slots = list(slots)
            vis.prime(slots)
        for slot in slots:
            slot_json = slot.get_schedule_json()
            if vis is not None and not vis.sees(slot):
                data.append(redact_schedule_json(slot_json, vis.hidden_label(slot)))
                continue
            if selected_phases:
                if slot.phase and (
                    slot.phase not in selected_phases
                    and slot.phase.job not in selected_phases
                ):
                    slot_json["display"] = "background"
            data.append(slot_json)
        return data

    def get_timeslots_objs(self, start_date, end_date):
        """
        Gets all timeslots overlapping the range

        Args:
            start_date (datetime): Start of the date range to clear
            end_date (datetime): End of the date range to clear

        Returns:
            queryset: affected_timeslots - Lists of affected timeslots
        """
        from django.utils import timezone

        tz = timezone.get_current_timezone()
        if isinstance(start_date, date) and not isinstance(start_date, datetime):
            start_date = datetime.combine(start_date, time.min).replace(tzinfo=tz)
        elif isinstance(start_date, datetime) and start_date.tzinfo is None:
            start_date = start_date.replace(tzinfo=tz)

        # Convert end_date to datetime (end of day if it's a date object)
        if isinstance(end_date, date) and not isinstance(end_date, datetime):
            # If end_date is a date, use the end of that day (23:59:59)
            end_date = datetime.combine(end_date, time.max).replace(tzinfo=tz)
        elif isinstance(end_date, datetime) and end_date.tzinfo is None:
            end_date = end_date.replace(tzinfo=tz)

        # Validate dates
        if start_date >= end_date:
            raise ValueError("Start date must be before end date")

        # Find timeslots that overlap with the range
        queryset = self.timeslots.filter(start__lt=end_date, end__gt=start_date)
        return queryset

    def get_timeslot_comments_objs(self, start_date, end_date):
        """
        Gets all timeslot comments overlapping the range

        Args:
            start_date (datetime): Start of the date range to clear
            end_date (datetime): End of the date range to clear

        Returns:
            queryset: affected_timeslot_comments - Lists of affected timeslot comments
        """
        from django.utils import timezone

        tz = timezone.get_current_timezone()
        if isinstance(start_date, date) and not isinstance(start_date, datetime):
            start_date = datetime.combine(start_date, time.min).replace(tzinfo=tz)
        elif isinstance(start_date, datetime) and start_date.tzinfo is None:
            start_date = start_date.replace(tzinfo=tz)

        # Convert end_date to datetime (end of day if it's a date object)
        if isinstance(end_date, date) and not isinstance(end_date, datetime):
            # If end_date is a date, use the end of that day (23:59:59)
            end_date = datetime.combine(end_date, time.max).replace(tzinfo=tz)
        elif isinstance(end_date, datetime) and end_date.tzinfo is None:
            end_date = end_date.replace(tzinfo=tz)

        # Validate dates
        if start_date >= end_date:
            raise ValueError("Start date must be before end date")

        # Find timeslots that overlap with the range
        queryset = self.timeslot_comments.filter(start__lt=end_date, end__gt=start_date)
        return queryset

    def clear_timeslots_in_range(
        self, start_date, end_date, respect_working_hours=True, slot_type_pks=None,
        exclude_pks=None,
    ):
        """
        Clear timeslots in a date range for the user.
        This method handles partial overlaps by splitting timeslots as needed.

        Args:
            start_date (datetime): Start of the date range to clear
            end_date (datetime): End of the date range to clear
            slot_type_pks (list|None): if given, only clear slots whose
                slot_type is in this list (e.g. delivery/project only) — used
                for the "destructive" schedule mode so leave/internal are kept.
            exclude_pks (iterable|None): slots to leave alone (e.g. ones the
                person clearing may not schedule).

        Returns:
            tuple: (affected_timeslots, created_timeslots) - Lists of affected and newly created timeslots
        """
        from django.utils import timezone
        from django.db import transaction
        from jobtracker.models import TimeSlot
        from jobtracker.models.timeslot import deferred_phase_dates
        from django.forms.models import model_to_dict

        def _fragment(**kwargs):
            # Leftover piece of an existing booking, not a new one, so it's
            # allowed even if the phase has since closed.
            fragment = TimeSlot(**kwargs)
            fragment.save(allow_closed_phase=True)
            return fragment

        # Ensure we have datetime objects with proper timezone
        tz = timezone.get_current_timezone()

        # Convert date to datetime (start of day)
        if isinstance(start_date, date) and not isinstance(start_date, datetime):
            start_date = datetime.combine(start_date, time.min).replace(tzinfo=tz)
        elif isinstance(start_date, datetime) and start_date.tzinfo is None:
            start_date = start_date.replace(tzinfo=tz)

        # Convert end_date to datetime (end of day if it's a date object)
        if isinstance(end_date, date) and not isinstance(end_date, datetime):
            # If end_date is a date, use the end of that day (23:59:59)
            end_date = datetime.combine(end_date, time.max).replace(tzinfo=tz)
        elif isinstance(end_date, datetime) and end_date.tzinfo is None:
            end_date = end_date.replace(tzinfo=tz)

        # Validate dates
        if start_date >= end_date:
            raise ValueError("Start date must be before end date")

        affected_timeslots = []
        created_timeslots = []

        # Find timeslots that overlap with the range
        # Resource Manager-owned slots are left alone (they're managed in RM).
        queryset = self.timeslots.filter(
            start__lt=end_date, end__gt=start_date
        ).exclude(TimeSlot.rm_managed_q())
        if slot_type_pks is not None:
            queryset = queryset.filter(slot_type_id__in=slot_type_pks)
        if exclude_pks:
            queryset = queryset.exclude(pk__in=list(exclude_pks))

        # Process each overlapping timeslot
        with transaction.atomic(), deferred_phase_dates():
            for slot in queryset:
                affected_timeslots.append(slot)

                # Case 1: Slot starts before range and ends after range (completely encompasses)
                if slot.start < start_date and slot.end > end_date:
                    # Create two new slots: one before and one after the range
                    slot_data = model_to_dict(
                        slot,
                        exclude=[
                            "id",
                            "start",
                            "end",
                            "user",
                            "slot_type",
                            "phase",
                            "project",
                        ],
                    )

                    # For the "before" slot, adjust the end time to working hours if needed
                    adjusted_end = self.adjust_to_working_hours(
                        start_date, is_end_time=True
                    )

                    # Only create "before" slot if it would have non-zero duration
                    if adjusted_end > slot.start:
                        before_slot = _fragment(
                            user=slot.user,
                            slot_type=slot.slot_type,
                            phase=slot.phase,
                            project=slot.project,
                            start=slot.start,
                            end=adjusted_end,
                            **slot_data,
                        )
                        created_timeslots.append(before_slot)

                    # For the "after" slot, adjust the start time to working hours if needed
                    if respect_working_hours:
                        adjusted_start = self.get_next_workday_start(end_date)
                    else:
                        adjusted_start = datetime.combine(
                            end_date.date() + timedelta(days=1),
                            time.min,
                        ).replace(tzinfo=end_date.tzinfo)

                    # Only create "after" slot if it would have non-zero duration
                    if slot.end > adjusted_start:
                        after_slot = _fragment(
                            user=slot.user,
                            start=adjusted_start,
                            slot_type=slot.slot_type,
                            phase=slot.phase,
                            project=slot.project,
                            end=slot.end,
                            **slot_data,
                        )
                        created_timeslots.append(after_slot)

                    slot.delete()

                # Case 2: Slot starts before range and ends within or at the end of range
                elif slot.start < start_date and slot.end <= end_date:
                    # Create one new slot before the range
                    slot_data = model_to_dict(
                        slot,
                        exclude=[
                            "id",
                            "start",
                            "end",
                            "user",
                            "slot_type",
                            "phase",
                            "project",
                        ],
                    )

                    # Adjust the end time to working hours if needed
                    adjusted_end = self.adjust_to_working_hours(
                        start_date, is_end_time=True
                    )

                    # Only create the new slot if it would have non-zero duration
                    if adjusted_end > slot.start:
                        before_slot = _fragment(
                            user=slot.user,
                            start=slot.start,
                            slot_type=slot.slot_type,
                            phase=slot.phase,
                            project=slot.project,
                            end=adjusted_end,
                            **slot_data,
                        )
                        created_timeslots.append(before_slot)

                    slot.delete()

                # Case 3: Slot starts within or at start of range and ends after range
                elif slot.start >= start_date and slot.end > end_date:
                    # Determine the appropriate start time for the new slot
                    if respect_working_hours:
                        adjusted_start = self.get_next_workday_start(end_date)
                    else:
                        adjusted_start = datetime.combine(
                            end_date.date() + timedelta(days=1),
                            time.min,
                        ).replace(tzinfo=end_date.tzinfo)

                    # Special case: If the slot ends too close to the adjusted start, don't create a new slot
                    if (
                        slot.end - adjusted_start
                    ).total_seconds() < 900:  # Less than 15 minutes
                        slot.delete()
                    else:
                        # Create one new slot after the range
                        slot_data = model_to_dict(
                            slot,
                            exclude=[
                                "id",
                                "start",
                                "end",
                                "user",
                                "slot_type",
                                "phase",
                                "project",
                            ],
                        )

                        after_slot = _fragment(
                            user=slot.user,
                            start=adjusted_start,
                            slot_type=slot.slot_type,
                            phase=slot.phase,
                            project=slot.project,
                            end=slot.end,
                            **slot_data,
                        )

                        created_timeslots.append(after_slot)
                        slot.delete()

                # Case 4: Slot is completely within the range
                else:
                    # Just delete the slot as it's completely covered by the range
                    slot.delete()

        return affected_timeslots, created_timeslots

    def clear_timeslot_comments_in_range(
        self, start_date, end_date, respect_working_hours=True, exclude_pks=None
    ):
        """
        Clear timeslots in a date range for the user.
        This method handles partial overlaps by splitting timeslots as needed.

        Args:
            start_date (datetime): Start of the date range to clear
            end_date (datetime): End of the date range to clear

        Returns:
            tuple: (affected_timeslots, created_timeslots) - Lists of affected and newly created timeslots
        """
        from django.utils import timezone
        from django.db import transaction
        from jobtracker.models import TimeSlotComment

        def _comment_fields(comment):
            # The pieces keep everything but the dates. By attname, so the
            # foreign keys (author, unit) copy as ids: model_to_dict gives
            # them under the field name, which create() rejects.
            return {
                f.attname: getattr(comment, f.attname)
                for f in comment._meta.concrete_fields
                if not f.primary_key and f.name not in ("start", "end", "user")
            }

        # Ensure we have datetime objects with proper timezone
        tz = timezone.get_current_timezone()

        # Convert date to datetime (start of day)
        if isinstance(start_date, date) and not isinstance(start_date, datetime):
            start_date = datetime.combine(start_date, time.min).replace(tzinfo=tz)
        elif isinstance(start_date, datetime) and start_date.tzinfo is None:
            start_date = start_date.replace(tzinfo=tz)

        # Convert end_date to datetime (end of day if it's a date object)
        if isinstance(end_date, date) and not isinstance(end_date, datetime):
            # If end_date is a date, use the end of that day (23:59:59)
            end_date = datetime.combine(end_date, time.max).replace(tzinfo=tz)
        elif isinstance(end_date, datetime) and end_date.tzinfo is None:
            end_date = end_date.replace(tzinfo=tz)

        # Validate dates
        if start_date >= end_date:
            raise ValueError("Start date must be before end date")

        affected_timeslots = []
        created_timeslots = []

        # Find timeslots that overlap with the range
        queryset = self.timeslot_comments.filter(start__lt=end_date, end__gt=start_date)
        if exclude_pks:
            # Comments the clearer can't see (another silo's) are left alone.
            queryset = queryset.exclude(pk__in=exclude_pks)

        # Process each overlapping timeslot
        with transaction.atomic():
            for slot in queryset:
                affected_timeslots.append(slot)

                # Case 1: Slot starts before range and ends after range (completely encompasses)
                if slot.start < start_date and slot.end > end_date:
                    # Create two new slots: one before and one after the range
                    slot_data = _comment_fields(slot)

                    # For the "before" slot, adjust the end time to working hours if needed
                    adjusted_end = self.adjust_to_working_hours(
                        start_date, is_end_time=True
                    )

                    # Only create "before" slot if it would have non-zero duration
                    if adjusted_end > slot.start:
                        before_slot = TimeSlotComment.objects.create(
                            user=slot.user,
                            start=slot.start,
                            end=adjusted_end,
                            **slot_data,
                        )
                        created_timeslots.append(before_slot)

                    # For the "after" slot, adjust the start time to working hours if needed
                    if respect_working_hours:
                        adjusted_start = self.get_next_workday_start(end_date)
                    else:
                        adjusted_start = datetime.combine(
                            end_date.date() + timedelta(days=1),
                            time.min,
                        ).replace(tzinfo=end_date.tzinfo)

                    # Only create "after" slot if it would have non-zero duration
                    if slot.end > adjusted_start:
                        after_slot = TimeSlotComment.objects.create(
                            user=slot.user,
                            start=adjusted_start,
                            end=slot.end,
                            **slot_data,
                        )
                        created_timeslots.append(after_slot)

                    slot.delete()

                # Case 2: Slot starts before range and ends within or at the end of range
                elif slot.start < start_date and slot.end <= end_date:
                    # Create one new slot before the range
                    slot_data = _comment_fields(slot)

                    # Adjust the end time to working hours if needed
                    adjusted_end = self.adjust_to_working_hours(
                        start_date, is_end_time=True
                    )

                    # Only create the new slot if it would have non-zero duration
                    if adjusted_end > slot.start:
                        before_slot = TimeSlotComment.objects.create(
                            user=slot.user,
                            start=slot.start,
                            end=adjusted_end,
                            **slot_data,
                        )
                        created_timeslots.append(before_slot)

                    slot.delete()

                # Case 3: Slot starts within or at start of range and ends after range
                elif slot.start >= start_date and slot.end > end_date:
                    # Determine the appropriate start time for the new slot
                    if respect_working_hours:
                        adjusted_start = self.get_next_workday_start(end_date)
                    else:
                        adjusted_start = datetime.combine(
                            end_date.date() + timedelta(days=1),
                            time.min,
                        ).replace(tzinfo=end_date.tzinfo)

                    # Special case: If the slot ends too close to the adjusted start, don't create a new slot
                    if (
                        slot.end - adjusted_start
                    ).total_seconds() < 900:  # Less than 15 minutes
                        slot.delete()
                    else:
                        # Create one new slot after the range
                        slot_data = _comment_fields(slot)

                        after_slot = TimeSlotComment.objects.create(
                            user=slot.user,
                            start=adjusted_start,
                            end=slot.end,
                            **slot_data,
                        )

                        created_timeslots.append(after_slot)
                        slot.delete()

                # Case 4: Slot is completely within the range
                else:
                    # Just delete the slot as it's completely covered by the range
                    slot.delete()

        return affected_timeslots, created_timeslots

    def get_holidays(self, start=None, end=None):
        from ..models import Holiday

        data = []

        today = timezone.now().today()
        start_of_week = today - timedelta(days=today.weekday())
        end_of_week = start_of_week + timedelta(days=6)

        start = start or start_of_week
        end = end or end_of_week

        slots = Holiday.objects.filter(
            Q(country=self.country) | Q(country__isnull=True),
            date__gte=start.date(),
            date__lte=end.date(),
        )
        for slot in slots:
            data.append(slot.get_schedule_json())
        return data

    def is_people_manager(self):
        if self.users_managed.exists() or self.users_acting_managed.exists():
            return True
        else:
            return False

    #: Fields whose change re-pins carry-over to the current leave year.
    def _leave_carry_snapshot(self):
        return self.__dict__.get("carry_over_leave")

    @classmethod
    def from_db(cls, db, field_names, values):
        instance = super().from_db(db, field_names, values)
        instance._leave_carry_before = instance._leave_carry_snapshot()
        return instance

    def refresh_from_db(self, *args, **kwargs):
        super().refresh_from_db(*args, **kwargs)
        self._leave_carry_before = self._leave_carry_snapshot()

    def _repin_leave_opening_year(self, kwargs):
        """A new or edited carry-over figure applies to the person's current
        leave year (otherwise an edit could land on a stale year and vanish).
        Moving the renewal date doesn't re-pin: the pinned date is read as
        "the leave year containing it" (utils.leave.opening_year)."""
        # Coerce raw values (e.g. strings from the CSV importer) first, so the
        # comparison and the year maths see real Decimals and dates.
        for name in ("carry_over_leave", "contracted_leave_renewal"):
            if name in self.__dict__ and self.__dict__[name] is not None:
                setattr(self, name, self._meta.get_field(name).to_python(self.__dict__[name]))
        update_fields = kwargs.get("update_fields")
        if update_fields is not None and "carry_over_leave" not in update_fields:
            return
        current = self._leave_carry_snapshot()
        if self.pk is not None:
            if not hasattr(self, "_leave_carry_before") or current is None:
                return  # not loaded from the DB / deferred: can't tell
            before = self._leave_carry_before
            if before is not None and current is not None and Decimal(str(before)) == Decimal(str(current)):
                return
        from ..utils.leave import leave_year_bounds

        self.leave_carry_over_year = leave_year_bounds(self)[0]
        # Computed before units were attached / with the old figure: drop them.
        for attr in [k for k in self.__dict__ if k.startswith("_leave_") and k.endswith("_cache")]:
            self.__dict__.pop(attr, None)
        if update_fields is not None:
            kwargs["update_fields"] = list(set(update_fields) | {"leave_carry_over_year"})
        self._leave_carry_before = current

    def save(self, *args, **kwargs):
        self._repin_leave_opening_year(kwargs)
        # Lets check if we're the only user...
        if User.objects.all().count() == 1:
            # We're the first real user. Bump us to superuser
            self.is_superuser = True
            self.is_staff = True
            super().save(*args, **kwargs)
            # Make sure they are a global admin too!
            g_admin, _ = Group.objects.get_or_create(
                name=settings.GLOBAL_GROUP_PREFIX
                + GlobalRoles.CHOICES[GlobalRoles.ADMIN][1]
            )
            self.groups.add(g_admin)
        return super().save(*args, **kwargs)

    def services_can_lead(self):
        from jobtracker.models import Service

        return Service.objects.filter(
            Q(skillsRequired__in=self.get_skills_specialist())
            | Q(skillsRequired__in=self.get_skills_alone())
        ).distinct()

    def services_can_contribute(self):
        from jobtracker.models import Service

        return Service.objects.filter(
            Q(skillsRequired__in=self.get_skills_support())
        ).distinct()

    def get_active_qualifications(self):
        from jobtracker.enums import QualificationStatus

        # Fast path: honour a prefetched `qualifications` cache (e.g. the
        # dashboard team tab) to avoid a per-user query. Falls back to a query
        # when not prefetched.
        if "qualifications" in getattr(self, "_prefetched_objects_cache", {}):
            return [
                q
                for q in self.qualifications.all()
                if q.status == QualificationStatus.AWARDED
            ]

        return self.qualifications.filter(
            status=QualificationStatus.AWARDED
        ).prefetch_related("qualification", "qualification__awarding_body")

    def _skills_by_rating(self, rating):
        # Fast path: honour a prefetched `skills` cache (e.g. the dashboard team
        # tab prefetches skills__skill__category) so rendering a card per report
        # doesn't fire a fresh Skill query per user. Falls back to a query when
        # not prefetched. Returns Skill instances either way, which remains valid
        # for the `Q(skillsRequired__in=...)` matching callers.
        from jobtracker.models import Skill

        if "skills" in getattr(self, "_prefetched_objects_cache", {}):
            return [us.skill for us in self.skills.all() if us.rating == rating]

        return (
            Skill.objects.filter(
                pk__in=self.skills.filter(rating=rating).values("skill")
            )
            .prefetch_related("category")
            .distinct()
        )

    def get_skills_specialist(self):
        return self._skills_by_rating(UserSkillRatings.SPECIALIST)

    def get_skills_alone(self):
        return self._skills_by_rating(UserSkillRatings.CAN_DO_ALONE)

    def get_skills_support(self):
        return self._skills_by_rating(UserSkillRatings.CAN_DO_WITH_SUPPORT)

    def __str__(self):
        if self.first_name and self.last_name:
            base_name = "{} {}".format(self.first_name, self.last_name)
            if self.alias:
                return "{} ({})".format(base_name, self.alias)
            else:
                return base_name
        else:
            return "{}".format(self.email)

    def get_average_qa_rating(
        self,
        qa_field,
        from_range=None,
        to_range=None,
    ):
        # Defaults were evaluated at import, freezing "now" at server start.
        to_range = to_range or timezone.now()
        from_range = from_range or to_range - relativedelta(months=12)
        my_reports = (
            self.get_reports()
            .filter(
                actual_completed_date__gte=from_range,
                actual_completed_date__lte=to_range,
            )
            .only(qa_field, "job_id")
        )
        total_reports = 0
        combined_score = 0
        total_score = 0

        for report in my_reports:
            # check we've got rating!
            rating = getattr(report, qa_field)
            if rating:
                combined_score = combined_score + (int(rating))
                total_reports = total_reports + 1

        if total_reports > 0:
            total_score = combined_score / total_reports

        return total_score

    def get_average_techqa_feedback(
        self,
        from_range=None,
        to_range=None,
    ):
        # Defaults were evaluated at import, freezing "now" at server start.
        to_range = to_range or timezone.now()
        from_range = from_range or to_range - relativedelta(months=12)
        return (
            self.get_reports()
            .filter(
                actual_completed_date__gte=from_range,
                actual_completed_date__lte=to_range,
            )
            .aggregate(avg_techqa_rating=Avg("techqa_report_rating"))[
                "avg_techqa_rating"
            ]
        )

    def get_average_presqa_feedback(
        self,
        from_range=None,
        to_range=None,
    ):
        # Defaults were evaluated at import, freezing "now" at server start.
        to_range = to_range or timezone.now()
        from_range = from_range or to_range - relativedelta(months=12)
        return (
            self.get_reports()
            .filter(
                actual_completed_date__gte=from_range,
                actual_completed_date__lte=to_range,
            )
            .aggregate(avg_presqa_rating=Avg("presqa_report_rating"))[
                "avg_presqa_rating"
            ]
        )

    def get_combined_average_qa_rating_12mo(self):
        from_range = timezone.now() - relativedelta(months=12)
        to_range = timezone.now()

        data = (
            self.get_reports()
            .filter(
                actual_completed_date__gte=from_range,
                actual_completed_date__lte=to_range,
            )
            .aggregate(
                avg_presqa_rating=Avg("presqa_report_rating"),
                avg_techqa_rating=Avg("techqa_report_rating"),
            )
        )
        presqa_rating = data["avg_presqa_rating"] or 0
        techqa_rating = data["avg_techqa_rating"] or 0

        # Handle cases where one or both ratings could be None
        if presqa_rating is None and techqa_rating is None:
            return 0  # or None, depending on what makes sense for your application

        if presqa_rating is None:
            return techqa_rating  # Return only the techqa rating if presqa is None

        if techqa_rating is None:
            return presqa_rating  # Return only the presqa rating if techqa is None

        # If both ratings are available, return their average
        return (presqa_rating + techqa_rating) / 2

    def get_average_qa_rating_12mo(self, qa_field):
        from django.db.models.functions import TruncMonth

        today = timezone.now()
        start = (today - relativedelta(months=12)).replace(day=1)

        # Single query: group by month, compute average per month
        monthly = (
            self.get_reports()
            .filter(
                actual_completed_date__gte=start,
                actual_completed_date__lte=today,
            )
            .exclude(**{qa_field: None})
            .exclude(**{qa_field: 0})
            .annotate(month=TruncMonth("actual_completed_date"))
            .values("month")
            .annotate(avg=Avg(qa_field))
            .order_by("month")
        )

        # Build a lookup from the query results
        avg_by_month = {row["month"].date(): row["avg"] or 0 for row in monthly}

        # Fill in all 13 months (some may have no data)
        months = []
        data = []
        for i in range(12, -1, -1):
            month_dt = today - relativedelta(months=i)
            first_of_month = month_dt.replace(day=1).date()
            months.append(str(first_of_month))
            data.append(avg_by_month.get(first_of_month, 0))

        return {"months": months, "data": data}

    def get_average_techqa_feedback_12mo(self):
        return self.get_average_qa_rating_12mo("techqa_report_rating")

    def get_average_presqa_feedback_12mo(self):
        return self.get_average_qa_rating_12mo("presqa_report_rating")

    def current_cost(self):
        if self.costs.all().exists():
            return self.costs.all().last()
        else:
            return None

    def update_cost(self, cost, effective_from=None):
        return UserCost.objects.create(
            user=self,
            effective_from=effective_from or timezone.now(),
            cost_per_hour=cost,
        )

    #### WORKING HOURS/DAYS STUFF
    ## Terms:
    ## working = when the business is open and staff "could" work
    ## available = when the individual is in work

    def get_working_hours(self):
        # Logic should be working hours from our org?
        data = dict()
        if self.unit_memberships.exists():
            data["start"] = self.unit_memberships.first().unit.businessHours_startTime
            data["end"] = self.unit_memberships.first().unit.businessHours_endTime
        else:
            # Do site defaults...
            data["start"] = time(9, 0, 0)
            data["end"] = time(17, 30, 0)
        return data

    # Helper function to adjust to working hours
    def adjust_to_working_hours(self, dt, is_end_time=False):
        """Adjust datetime to respect working hours"""
        working_hours = self.get_working_hours()

        day_start = datetime.combine(dt.date(), working_hours["start"]).replace(
            tzinfo=dt.tzinfo
        )
        day_end = datetime.combine(dt.date(), working_hours["end"]).replace(
            tzinfo=dt.tzinfo
        )

        # If it's an end time and falls in the middle of a day, use end of workday
        if (
            is_end_time
            and dt.time() > working_hours["start"]
            and dt.time() < working_hours["end"]
        ):
            return day_end

        # If it's a start time and falls in the middle of a day, use start of workday
        if (
            not is_end_time
            and dt.time() > working_hours["start"]
            and dt.time() < working_hours["end"]
        ):
            return day_start

        # For start times: if before workday start, use workday start
        if not is_end_time and dt.time() < working_hours["start"]:
            return day_start

        # For end times: if after workday end, use workday end
        if is_end_time and dt.time() > working_hours["end"]:
            return day_end

        # For start times: if after workday end, use next day's workday start
        if not is_end_time and dt.time() > working_hours["end"]:
            next_day = (dt + timedelta(days=1)).date()
            return datetime.combine(next_day, working_hours["start"]).replace(
                tzinfo=dt.tzinfo
            )

        # For end times: if before workday start, use previous day's workday end
        if is_end_time and dt.time() < working_hours["start"]:
            prev_day = (dt - timedelta(days=1)).date()
            return datetime.combine(prev_day, working_hours["end"]).replace(
                tzinfo=dt.tzinfo
            )

        return dt

    # Helper function to get next workday start
    def get_next_workday_start(self, dt):
        """Get the start of the next workday"""
        next_day = (dt + timedelta(days=1)).date()
        working_hours = self.get_working_hours()
        return datetime.combine(next_day, working_hours["start"]).replace(
            tzinfo=dt.tzinfo
        )

    def get_availability_perc(self, start_date=None, end_date=None):
        util = self.calculate_user_utilization(start_date=start_date, end_date=end_date)
        if util["available_percentage"]:
            return util["available_percentage"]
        else:
            return 0

    def get_utilisation_perc(self, start_date=None, end_date=None):
        util = self.calculate_user_utilization(start_date=start_date, end_date=end_date)
        if util["utilisation_percentage"]:
            return util["utilisation_percentage"]
        else:
            return 0

    def get_stats(self, org=None, start_date=None, end_date=None):
        data = {
            "ranged": {},
            "availability": {},
            "service_breakdown": {},
        }
        # clean vars
        if not start_date:
            start_date = timezone.now() - timedelta(days=30)
        if not end_date:
            end_date = timezone.now()

        # Ensure that the start date is before or equal to the end date.
        if start_date > end_date:
            start_date, end_date = end_date, start_date
        # Make sure dates are in same TZ and at max range
        start_date = timezone.make_aware(
            datetime.combine(start_date, datetime.min.time())
        )
        end_date = timezone.make_aware(datetime.combine(end_date, datetime.max.time()))

        if not org and self.unit_memberships.count() > 0:
            org = self.unit_memberships.first().unit

        # ranged stats
        data["ranged"]["org"] = org
        data["ranged"]["start_date"] = start_date
        data["ranged"]["end_date"] = end_date

        data["availability"] = self.calculate_user_utilization(start_date, end_date)

        # Get future availability
        data["upcoming_availability"] = self.get_upcoming_availability()

        # Get service breakdown
        # data["service_breakdown"] = self.get_service_breakdown(
        #     avail_start, avail_eightweeks
        # )

        return data

    def calculate_user_utilization(self, start_date, end_date, org=None):
        """
        Calculate utilisation statistics for a user within a date range.

        Delegates all day-classification and percentage maths to the central
        engine in :mod:`chaotica_utils.utils.utilisation` so the formula lives
        in exactly one place. See that module for the definition of utilisation
        and what is excluded.

        Args:
            start_date: datetime object for the start of the period
            end_date: datetime object for the end of the period
            org: optional OrganisationalUnit whose working days to use

        Returns:
            dict: see :func:`chaotica_utils.utils.utilisation.calculate_utilisation`
        """
        from .models import Holiday
        from ..utils import calculate_utilisation, classify_delivery_slot

        # Holidays for the user's country plus any global (country=NULL) ones.
        holidays = Holiday.objects.filter(
            Q(country=self.country) | Q(country__isnull=True),
            date__range=(start_date, end_date),
        ).values_list("date", flat=True)
        holiday_dates = set(
            h.date() if isinstance(h, timezone.datetime) else h for h in holidays
        )

        # Prefer the unit's configured working days, else the global default.
        if not org and self.unit_memberships.count() > 0:
            org = self.unit_memberships.first().unit
        if org:
            working_days = org.businessHours_days
        else:
            working_days = json.loads(config.DEFAULT_WORKING_DAYS)

        # Fetch overlapping timeslots and reduce each to the flags the engine
        # needs. slot_type__is_working=False marks non-working time (leave/sick).
        timeslots = self.timeslots.filter(
            start__date__lte=end_date, end__date__gte=start_date
        ).values(
            "start",
            "end",
            "phase__status",
            "project__state",
            "project__deliverable",
            "slot_type__is_working",
        )

        slots = [
            {"start": ts["start"], "end": ts["end"], **classify_delivery_slot(ts)}
            for ts in timeslots
        ]

        return calculate_utilisation(
            slots, start_date, end_date, working_days, holiday_dates
        )

    def get_billing_allocation(self, start_date, end_date):
        """Billing-code allocation for this user over a date range.

        Delegates to :func:`chaotica_utils.utils.build_user_code_allocation`;
        mirrors :meth:`calculate_user_utilization`. Returns ``per_day`` and
        ``per_code`` breakdowns — see that function for the shape.
        """
        from ..utils import build_user_code_allocation

        return build_user_code_allocation(self, start_date, end_date)

    def get_support_budget(self, start=None, end=None):
        """Support-team budget roll-up for this user across active jobs.

        Delegates to :func:`chaotica_utils.utils.build_user_support_budget`.
        Draws are filtered to ``[start, end]`` when provided.
        """
        from ..utils import build_user_support_budget

        return build_user_support_budget(self, start=start, end=end)

    def get_upcoming_availability(self, org=None):
        data = {}
        # Get future availability
        # these values are not reliant on start_date and end_date
        avail_start = timezone.now() - timedelta(days=timezone.now().weekday())

        for rang, days_ahead in UpcomingAvailabilityRanges.DEFAULT.items():
            avail = avail_start + timedelta(days=days_ahead)

            data[rang] = self.calculate_user_utilization(avail_start, avail, org=org)

        return data

    def get_service_breakdown(self, start_date=None, end_date=None, rank_count=5):
        from jobtracker.models import Service

        top_services = Service.objects.annotate(
            participation_count=Count(
                "phases__timeslots",
                filter=Q(
                    phases__timeslots__user=self,
                    phases__timeslots__start__gte=start_date,
                    phases__timeslots__end__lte=end_date,
                ),
            )
        ).order_by("-participation_count")[:rank_count]

        (Q(start__gte=start_date) & Q(end__lte=end_date))
        return top_services

    def get_distance_to_city(self, target_city):
        """
        Calculate distance in kilometers between user's city and target city using Haversine formula.
        Returns None if either city lacks coordinates.
        """
        if not self.city or not target_city:
            return None

        if not (
            self.city.latitude
            and self.city.longitude
            and target_city.latitude
            and target_city.longitude
        ):
            return None

        # Haversine formula
        import math

        # Convert to radians
        lat1 = math.radians(self.city.latitude)
        lon1 = math.radians(self.city.longitude)
        lat2 = math.radians(target_city.latitude)
        lon2 = math.radians(target_city.longitude)

        # Differences
        dlat = lat2 - lat1
        dlon = lon2 - lon1

        # Haversine formula
        a = (
            math.sin(dlat / 2) ** 2
            + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
        )
        c = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))

        # Earth's radius in kilometers
        R = 6371.0

        return R * c

    def get_distance_to_coordinates(self, target_lat, target_lon):
        """
        Calculate distance in kilometers between user's city and target coordinates.
        Returns None if user city lacks coordinates.
        """
        if not self.city or not (self.city.latitude and self.city.longitude):
            return None

        import math

        # Convert to radians
        lat1 = math.radians(self.city.latitude)
        lon1 = math.radians(self.city.longitude)
        lat2 = math.radians(target_lat)
        lon2 = math.radians(target_lon)

        # Differences
        dlat = lat2 - lat1
        dlon = lon2 - lon1

        # Haversine formula
        a = (
            math.sin(dlat / 2) ** 2
            + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
        )
        c = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))

        # Earth's radius in kilometers
        R = 6371.0

        return R * c


@receiver(post_save, sender=User)
def create_default_notification_settings(sender, instance, created, **kwargs):
    """Set up default notification preferences for new users"""
    if created:
        from notifications.models import NotificationSubscription
        from notifications.enums import NotificationTypes

        # Create subscriptions for basic notification types
        default_notification_types = [
            NotificationTypes.SYSTEM,
            NotificationTypes.LEAVE_APPROVED,
            NotificationTypes.LEAVE_REJECTED,
            # Add more as needed
        ]

        for notification_type in default_notification_types:
            NotificationSubscription.objects.create(
                user=instance,
                notification_type=notification_type,
                email_enabled=True,
                in_app_enabled=True,
            )


class UserCost(models.Model):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET(get_sentinel_user),
        related_name="costs",
    )
    effective_from = models.DateField(
        verbose_name="Effective From",
        null=True,
        blank=True,
        help_text="Date cost applies from",
    )
    cost_per_hour = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
        verbose_name="Cost Per Hour",
        help_text="Cost of the user per hour",
    )

    class Meta:
        ordering = ["user", "-effective_from"]
        unique_together = ["user", "effective_from"]

    def __str__(self):
        return "{} {}".format(str(self.user), str(self.cost_per_hour))

    @classmethod
    def cost_on(cls, user, on_date):
        """Return the loaded cost-per-hour effective for ``user`` on ``on_date``.

        Date-aware lookup: picks the latest row whose ``effective_from`` is on or
        before ``on_date``, falling back to any undated row (``effective_from``
        NULL is treated as "applies always"). Returns a Decimal or None.

        NB: this deliberately uses explicit ordering rather than the Meta default
        + ``.last()`` (as TimeSlot.cost() does), which returns the *oldest*
        eligible rate.
        """
        if user is None or on_date is None:
            return None
        dated = (
            cls.objects.filter(user=user, effective_from__lte=on_date)
            .order_by("-effective_from")
            .first()
        )
        if dated is not None:
            return dated.cost_per_hour
        # Fall back to an undated ("applies always") row if present.
        undated = (
            cls.objects.filter(user=user, effective_from__isnull=True)
            .order_by("-pk")
            .first()
        )
        return undated.cost_per_hour if undated is not None else None
