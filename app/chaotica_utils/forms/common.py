from django.contrib.auth.forms import UserCreationForm
from django.utils import timezone
from django.utils.html import format_html
from django import forms
from ..models import LeaveRequest, User, Group, UserInvitation, Holiday, Language
from ..enums import LeaveRequestTypes
from crispy_forms.helper import FormHelper
from crispy_forms.bootstrap import (
    StrictButton,
    TabHolder,
    Tab,
)
from crispy_forms.layout import Layout, Row, Column, Field, Div, HTML
from crispy_bootstrap5.bootstrap5 import FloatingField, Switch
from django_countries.widgets import CountrySelectWidget
from django_countries.fields import CountryField
from constance.admin import ConstanceForm
from django_select2 import forms as s2forms
import pytz
from datetime import datetime, timedelta
from django.conf import settings
from constance import config
from bootstrap_datepicker_plus.widgets import (
    DatePickerInput,
    DateTimePickerInput,
)
from django.core.files.images import get_image_dimensions
from business_duration import businessDuration
from django.contrib import messages
from django_clamav.validators import validate_file_infection
import tempfile
import os
import gzip
import logging
from django.core.exceptions import ValidationError
import tarfile
from cities_light.models import City


MAX_BACKUP_SIZE = getattr(
    settings, "MAX_BACKUP_SIZE", 500 * 1024 * 1024
)  # 500MB default


class DatabaseRestoreForm(forms.Form):
    backup_file = forms.FileField(
        label="Backup File",
        help_text="Select a .gz database backup file",
        required=True,
    )
    confirm = forms.BooleanField(
        label="I understand this will overwrite the current database",
        help_text="This action cannot be undone. All current data will be replaced.",
        required=False,  # We'll handle this separately for the two-step process
    )

    db_confirmed_restore = forms.BooleanField(
        widget=forms.HiddenInput(), required=False, initial=False
    )

    def __init__(self, *args, **kwargs):
        super(DatabaseRestoreForm, self).__init__(*args, **kwargs)
        self.helper = FormHelper(self)
        self.helper.form_tag = False
        self.helper.layout = Layout(
            Row(
                Column(
                    Field("backup_file"),
                    css_class="input-group input-group-dynamic",
                ),
                Column(
                    Field("confirm"),
                    css_class="input-group input-group-dynamic",
                ),
            ),
            Row(
                Field("db_confirmed_restore"),
                StrictButton(
                    "Restore Database",
                    type="submit",
                    id="db-restore-submit-btn",
                    css_class="btn btn-danger w-100 mb-3",
                ),
            ),
        )

    def clean_backup_file(self):
        backup_file = self.cleaned_data["backup_file"]

        # Check file size
        if backup_file.size > MAX_BACKUP_SIZE:
            max_size_mb = MAX_BACKUP_SIZE / (1024 * 1024)
            raise ValidationError(
                f"File too large. Maximum size is {max_size_mb:.1f}MB. "
                f"Your file is {backup_file.size / (1024 * 1024):.1f}MB."
            )

        # Check file extension
        if not backup_file.name.endswith(".gz"):
            raise ValidationError(
                "Invalid file extension. File must be a .gz (gzip) backup file."
            )

        # Save to temporary file for gzip validation
        with tempfile.NamedTemporaryFile(delete=False, suffix=".gz") as tmp_file:
            for chunk in backup_file.chunks():
                tmp_file.write(chunk)
            temp_path = tmp_file.name

        # Validate gzip format
        try:
            with gzip.open(temp_path, "rb") as gz_file:
                # Try to read first 1KB to verify it's valid
                test_data = gz_file.read(1024)
                if not test_data:
                    raise ValidationError("Backup file appears to be empty.")
        except gzip.BadGzipFile:
            raise ValidationError(
                "Invalid gzip file. Please upload a valid database backup file."
            )
        except Exception as e:
            raise ValidationError(f"Error validating backup file: {str(e)}")
        finally:
            # Clean up temp file
            if os.path.exists(temp_path):
                os.remove(temp_path)

        return backup_file

    def clean(self):
        cleaned_data = super().clean()

        # Only enforce confirmation if we're in the confirmation step
        if self.data.get("confirmed_restore") == "true" and not cleaned_data.get(
            "confirm"
        ):
            raise ValidationError(
                {
                    "confirm": "You must confirm that you understand this action will overwrite the database."
                }
            )

        return cleaned_data


MAX_BACKUP_SIZE = getattr(
    settings, "MAX_BACKUP_SIZE", 500 * 1024 * 1024
)  # 500MB default
MAX_MEDIA_BACKUP_SIZE = getattr(
    settings, "MAX_MEDIA_BACKUP_SIZE", 2 * 1024 * 1024 * 1024
)  # 2GB default for media


class MediaRestoreForm(forms.Form):
    backup_file = forms.FileField(
        label="Media Backup File",
        help_text="Select a .tar.gz media backup file",
        required=True,
    )
    confirm = forms.BooleanField(
        label="I understand this will overwrite the current media files",
        help_text="This action cannot be undone. All current media files will be replaced.",
        required=False,
    )

    media_confirmed_restore = forms.BooleanField(
        widget=forms.HiddenInput(), required=False, initial=False
    )

    def __init__(self, *args, **kwargs):
        super(MediaRestoreForm, self).__init__(*args, **kwargs)
        self.helper = FormHelper(self)
        self.helper.form_tag = False
        self.helper.layout = Layout(
            Row(
                Column(
                    Field("backup_file"),
                    css_class="input-group input-group-dynamic",
                ),
                Column(
                    Field("confirm"),
                    css_class="input-group input-group-dynamic",
                ),
            ),
            Row(
                Field("media_confirmed_restore"),
                StrictButton(
                    "Restore Media",
                    type="submit",
                    id="media-restore-submit-btn",
                    css_class="btn btn-danger w-100 mb-3",
                ),
            ),
        )

    def clean_backup_file(self):
        backup_file = self.cleaned_data["backup_file"]

        # Check file size (larger limit for media)
        if backup_file.size > MAX_MEDIA_BACKUP_SIZE:
            max_size_gb = MAX_MEDIA_BACKUP_SIZE / (1024 * 1024 * 1024)
            raise ValidationError(
                f"File too large. Maximum size is {max_size_gb:.1f}GB. "
                f"Your file is {backup_file.size / (1024 * 1024 * 1024):.2f}GB."
            )

        # Check file extension
        if not (
            backup_file.name.endswith(".tar.gz") or backup_file.name.endswith(".tgz")
        ):
            raise ValidationError(
                "Invalid file extension. File must be a .tar.gz or .tgz (compressed tar) backup file."
            )

        # Save to temporary file for validation
        with tempfile.NamedTemporaryFile(delete=False, suffix=".tar.gz") as tmp_file:
            for chunk in backup_file.chunks():
                tmp_file.write(chunk)
            temp_path = tmp_file.name

        # Validate tar.gz format
        try:
            # First check if it's a valid gzip
            with gzip.open(temp_path, "rb") as gz_file:
                # Try to read a small amount
                test_data = gz_file.read(512)  # tar header is 512 bytes
                if not test_data:
                    raise ValidationError("Media backup file appears to be empty.")

            # Then check if it's a valid tar file
            with tarfile.open(temp_path, "r:gz") as tar:
                # Just try to read the members list
                members = tar.getmembers()
                if not members:
                    raise ValidationError("Media backup archive is empty.")

        except gzip.BadGzipFile:
            raise ValidationError(
                "Invalid compressed file. Please upload a valid .tar.gz media backup file."
            )
        except tarfile.TarError as e:
            raise ValidationError(
                f"Invalid tar archive: {str(e)}. Please upload a valid media backup file."
            )
        except Exception as e:
            raise ValidationError(f"Error validating media backup file: {str(e)}")
        finally:
            # Clean up temp file
            if os.path.exists(temp_path):
                os.remove(temp_path)

        return backup_file

    def clean(self):
        cleaned_data = super().clean()

        # Only enforce confirmation if we're in the confirmation step
        if self.data.get("confirmed_restore") == "true" and not cleaned_data.get(
            "confirm"
        ):
            raise ValidationError(
                {
                    "confirm": "You must confirm that you understand this action will overwrite the media files."
                }
            )

        return cleaned_data


class HolidayForm(forms.ModelForm):
    def __init__(self, *args, **kwargs):
        super(HolidayForm, self).__init__(*args, **kwargs)
        self.helper = FormHelper(self)
        self.helper.form_tag = False
        # Native date input: the datepicker-plus widget needs its form media,
        # which an AJAX-loaded modal never loads, so it rendered as bare text.
        self.fields["date"].widget = forms.DateInput(
            attrs={"type": "date"}, format="%Y-%m-%d"
        )
        self.helper.layout = Layout(
            Row(
                Column(
                    Div(
                        FloatingField("country"),
                        css_class="input-group input-group-dynamic",
                    )
                ),
                Column(
                    Div(
                        FloatingField("date"),
                        css_class="input-group input-group-dynamic",
                    )
                ),
            ),
            Row(
                Div(
                    FloatingField("reason"), css_class="input-group input-group-dynamic"
                ),
            ),
        )

    class Meta:
        model = Holiday
        fields = [
            "date",
            "country",
            "reason",
        ]


class HolidayImportLibForm(forms.Form):
    country = CountryField().formfield()

    def __init__(self, *args, **kwargs):
        super(HolidayImportLibForm, self).__init__(*args, **kwargs)
        self.helper = FormHelper(self)
        self.helper.form_tag = False
        self.helper.layout = Layout(
            Row(
                Div(
                    FloatingField("country"),
                    css_class="input-group input-group-dynamic",
                ),
            ),
        )

    class Meta:
        fields = [
            "country",
        ]
        widgets = {"country": CountrySelectWidget()}


class CustomConfigForm(ConstanceForm):
    """Site-wide configuration, grouped into tabs and rendered with widgets that
    suit each value's data type (booleans as switches, colours/choices with their
    native widgets, everything else as a floating text/number field).

    Every ``CONSTANCE_CONFIG`` key is explicitly placed in a tab below. Anything
    not placed (e.g. a newly-added key) is caught by ``_used`` tracking and appended
    to a fallback "Other" tab, so a setting can never silently disappear from the UI.
    """

    def __init__(self, *args, **kwargs):
        super(CustomConfigForm, self).__init__(*args, **kwargs)
        self.helper = FormHelper(self)
        self.helper.form_tag = False
        for field in self.fields:
            if field in settings.CONSTANCE_CONFIG:
                self.fields[field].help_text = settings.CONSTANCE_CONFIG[field][1]

        # Track which keys we've laid out so none are missed (see _other_tab).
        self._used = set()

        def fld(name):
            """Render one config key with the widget best matching its data type."""
            self._used.add(name)
            cfg = settings.CONSTANCE_CONFIG.get(name)
            default = cfg[0] if cfg else None
            custom_type = cfg[2] if cfg and len(cfg) > 2 else None
            if isinstance(default, bool):
                # Toggle switch for on/off flags.
                return Switch(name)
            if custom_type:
                # Colour picker / choice select — keep the field's native widget.
                return Field(name)
            # Numbers and short strings read best as floating-label inputs.
            return FloatingField(name)

        def sect(title, *names, help=None):
            """A bordered, titled card of related settings."""
            body = [HTML(f'<h6 class="text-body-emphasis mb-1">{title}</h6>')]
            body.append(
                HTML(f'<p class="text-body-tertiary fs-9 mb-3">{help}</p>')
                if help
                else HTML('<div class="mb-3"></div>')
            )
            body.extend(fld(n) for n in names)
            return Div(
                *body,
                css_class="border border-translucent rounded-3 bg-body-emphasis p-3 mb-3",
            )

        def col(*sections):
            return Column(*sections, css_class="col-12 col-md-6 col-xl-4")

        tabs = [
            Tab(
                "General",
                Row(
                    col(
                        sect(
                            "Support Links",
                            "SUPPORT_DOC_URL",
                            "SUPPORT_MAILBOX",
                            "SUPPORT_ISSUES",
                        ),
                    ),
                    col(
                        sect(
                            "Site Notice",
                            "SITE_NOTICE_ENABLED",
                            "SITE_NOTICE_COLOUR",
                            "SITE_NOTICE_MSG",
                            help="Show a banner across every page.",
                        ),
                    ),
                    col(
                        sect(
                            "Site Status",
                            "MAINTENANCE_MODE",
                            "EMAIL_ENABLED",
                            help="Operational toggles affecting the whole site.",
                        ),
                        sect(
                            "Reminders",
                            "SKILLS_REVIEW_DAYS",
                            "PROFILE_REVIEW_DAYS",
                        ),
                        sect(
                            "Localisation",
                            "SITE_DATE_FORMAT",
                            help="Date-picker display format (flatpickr tokens). "
                            "Django-rendered dates follow the LANGUAGE_CODE setting.",
                        ),
                    ),
                ),
            ),
            Tab(
                "Access",
                Row(
                    col(
                        sect(
                            "Authentication",
                            "LOCAL_LOGIN_ENABLED",
                            "ADFS_ENABLED",
                            "ADFS_AUTO_LOGIN",
                            "SSO_GRANT_DEFAULT_ROLE",
                            "API_OAUTH2_ENABLED",
                        ),
                    ),
                    col(
                        sect(
                            "Registration & Invites",
                            "REGISTRATION_ENABLED",
                            "INVITE_ENABLED",
                            "USER_INVITE_EXPIRY",
                            "ALLOWED_SIGNUP_EMAIL_DOMAINS",
                        ),
                    ),
                ),
            ),
            Tab(
                "Scheduling",
                Row(
                    col(
                        sect(
                            "Work Settings",
                            "DEFAULT_HOURS_IN_DAY",
                            "DEFAULT_WORKING_DAYS",
                            "TIMESHEET_PERIOD_START_DAYS",
                            help="Timesheet period start days drive the period "
                            "navigation on the billing-codes page (e.g. '1,15').",
                        ),
                        sect(
                            "Schedule Thresholds",
                            "SCHEDULE_THRESHOLD_SUCCESS",
                            "SCHEDULE_THRESHOLD_INFO",
                            help="% scheduled vs scoped for the indicator colour. 0% (grey) and over 100% (red) are fixed.",
                        ),
                    ),
                    col(
                        sect(
                            "Phase Deadlines",
                            "DAYS_TO_TQA",
                            "DAYS_TO_PQA",
                            "DAYS_TO_DELIVERY",
                        ),
                        sect(
                            "Late Notification Intervals",
                            "PRECHECK_LATE_HOURS",
                            "TQA_LATE_HOURS",
                            "PQA_LATE_HOURS",
                            "DELIVERY_LATE_HOURS",
                        ),
                        sect(
                            "Stale Alarms",
                            "STALE_PHASE_DAYS",
                            "STALE_POSTPONED_DAYS",
                            "STALE_JOB_DAYS",
                        ),
                    ),
                    col(
                        sect(
                            "Job / Phase IDs",
                            "JOB_ID_START",
                            "PROJECT_ID_START",
                        ),
                        sect(
                            "Service Categories",
                            "SERVICE_CATEGORY_RESTRICT_TO_UNITS",
                            help="Org units can offer service categories (on the "
                            "unit's edit page). Their categories are always listed "
                            "first in that unit's pickers; turn this on to also "
                            "hide other units' categories from them.",
                        ),
                        sect(
                            "Unit Silos",
                            "UNIT_SILOS_ENABLED",
                            help="Set up unit categories (Organisational Units "
                            "page) and restricted clients first, then switch "
                            "this on.",
                        ),
                        sect(
                            "Deliverable Labels",
                            "PHASE_LABEL_DELIVERABLE",
                            "PHASE_LABEL_REPORT_DATA",
                            "PHASE_LABEL_TECH_DATA",
                            help="Rename the deliverable link fields on the phase Deliverables tab. Field names are unchanged — this only relabels the UI.",
                        ),
                    ),
                ),
            ),
            Tab(
                "Leave",
                Row(
                    col(
                        sect(
                            "Leave",
                            "LEAVE_DAYS_NOTICE",
                            "LEAVE_HISTORY_MONTHS",
                            "LEAVE_ENFORCE_LIMIT",
                            "LEAVE_AUTO_ROLLOVER",
                            "LEAVE_CARRY_OVER_MAX",
                            "LEAVE_FALLBACK_APPROVER",
                        ),
                    ),
                ),
            ),
            Tab(
                "Finance",
                Row(
                    col(
                        sect(
                            "Support Team",
                            "SUPPORT_PREMIUM_DEFAULT",
                            help="Default % of a job's revenue reserved for the "
                            "support-team pool. Org units and individual jobs can "
                            "override this.",
                        ),
                    ),
                    col(
                        sect(
                            "Billing Codes",
                            "BILLING_DUPLICATE_CODE_POLICY",
                            help="How to attribute a day's hours when it maps to "
                            "more than one billing code (on the Billing Codes page).",
                        ),
                    ),
                ),
            ),
            Tab(
                "Appearance",
                Row(
                    col(
                        sect(
                            "Schedule Colours",
                            "SCHEDULE_SHADE_AVAILABLE",
                            "SCHEDULE_COLOR_AVAILABLE",
                            "SCHEDULE_COLOR_UNAVAILABLE",
                            "SCHEDULE_COLOR_INTERNAL",
                            "SCHEDULE_COLOR_PROJECT",
                            "SCHEDULE_COLOR_COMMENT",
                        ),
                    ),
                    col(
                        sect(
                            "Phase Colours",
                            "SCHEDULE_COLOR_PHASE",
                            "SCHEDULE_COLOR_PHASE_CONFIRMED",
                            "SCHEDULE_COLOR_PHASE_AWAY",
                            "SCHEDULE_COLOR_PHASE_CONFIRMED_AWAY",
                        ),
                    ),
                    col(
                        sect(
                            "Theme & Fun",
                            "SNOW_ENABLED",
                            "CHRISTMAS_LIGHTS_ENABLED",
                            "CHRISTMAS_TREE_ENABLED",
                            "KONAMI_ENABLED",
                            "EASTEREGG_GAMES_ENABLED",
                            "FAKE_HONEYPOT_ENABLED",
                            "ENTROPY_METER_ENABLED",
                        ),
                    ),
                ),
            ),
            Tab(
                "Notifications",
                Row(
                    col(
                        sect(
                            "Notification Recipients",
                            "NOTIFICATION_POOL_SCOPING_EMAIL_RCPTS",
                            "NOTIFICATION_POOL_SCHEDULING_EMAIL_RCPTS",
                            "NOTIFICATION_POOL_TQA_EMAIL_RCPTS",
                            "NOTIFICATION_POOL_PQA_EMAIL_RCPTS",
                            help="Extra addresses cc'd on each pool's notifications (comma-separated).",
                        ),
                    ),
                    col(
                        sect(
                            "Calendar Feeds",
                            "CALENDAR_FEED_ENABLED",
                            "CALENDAR_FAMILY_FEED_ENABLED",
                        ),
                    ),
                ),
            ),
            Tab(
                "Integrations",
                Row(
                    col(
                        sect(
                            "Resource Manager",
                            "RM_SYNC_ENABLED",
                            "RM_SYNC_API_SITE",
                            "RM_SYNC_API_TOKEN",
                            "RM_SYNC_STALE_TIMEOUT",
                            "RM_WARNING_MSG",
                        ),
                    ),
                ),
            ),
        ]

        # Safety net: surface any config key not explicitly placed above so new
        # settings are never hidden. 'version' is ConstanceForm's own hidden field.
        missed = [
            k
            for k in settings.CONSTANCE_CONFIG
            if k not in self._used and k in self.fields
        ]
        if missed:
            tabs.append(
                Tab(
                    "Other",
                    Row(col(sect("Uncategorised", *missed))),
                )
            )

        self.helper.layout = Layout(TabHolder(*tabs, css_id="settings-tabs"))


class LeaveRequestForm(forms.ModelForm):
    """Request leave in whole days, with an optional afternoon start / morning
    end for half days. Checks come from ``utils.leave.assess_request`` (shared
    with the live summary): hard problems block saving; soft ones (short
    notice, over balance, clashing work) need ticking "I understand"."""

    # On a one-day request start_part picks full / morning / afternoon; over
    # several days only an afternoon start (and a morning end) make sense.
    START_PARTS = (("full", "Full day"), ("am", "Morning only"), ("pm", "Afternoon only"))
    MAX_SPAN_DAYS = 366
    END_PARTS = (("full", "Full day"), ("am", "Morning only"))

    # Set by the single date-range picker on the page (hidden inputs).
    start_day = forms.DateField(label="First day", widget=forms.HiddenInput())
    start_part = forms.ChoiceField(
        choices=START_PARTS, initial="full", widget=forms.RadioSelect, label=""
    )
    end_day = forms.DateField(label="Last day", widget=forms.HiddenInput())
    end_part = forms.ChoiceField(
        choices=END_PARTS, initial="full", widget=forms.RadioSelect, label=""
    )
    acknowledge = forms.BooleanField(
        required=False, label="I understand — send the request anyway"
    )

    def __init__(self, *args, **kwargs):
        self.request = kwargs.pop("request", None)
        super().__init__(*args, **kwargs)
        self.assessment = None
        self.fields["type_of_leave"].choices = LeaveRequestTypes.FORM_CHOICES
        self.fields["type_of_leave"].label = "Type"
        self.fields["notes"].label = "Note for your approver (optional)"
        self.fields["notes"].widget = forms.Textarea(attrs={"rows": 3})
        # No default dates: the page opens on "pick your dates" rather than
        # warnings about a day the person never chose.

    def clean(self):
        from ..utils.leave import assess_request, request_datetimes

        cleaned = super().clean()
        start_day, end_day = cleaned.get("start_day"), cleaned.get("end_day")
        if not (start_day and end_day):
            return cleaned
        if end_day < start_day:
            self.add_error("end_day", "The last day is before the first day.")
            return cleaned
        # Keep requests (and the live preview, which shares this form) to
        # sensible dates: counting walks every day, so unbounded ranges are slow.
        from ..utils.leave import user_today

        today = user_today(self.request.user)
        if (end_day - start_day).days + 1 > self.MAX_SPAN_DAYS:
            self.add_error("end_day", "A request can cover at most a year. Split longer leave into separate requests.")
            return cleaned
        if start_day < today - timedelta(days=366) or end_day > today + timedelta(days=731):
            self.add_error("start_day", "Choose dates within the last year and the next two years.")
            return cleaned
        start_part = cleaned.get("start_part") or "full"
        end_part = cleaned.get("end_part") or "full"
        if start_day == end_day and start_part == "pm" and end_part == "am":
            self.add_error("start_part", "For a single half day, choose morning or afternoon, not both.")
            return cleaned
        if start_day != end_day and start_part == "am":
            self.add_error(
                "start_part",
                "Over several days, the first day can only be a full day or start in the afternoon.",
            )
            return cleaned
        start, end = request_datetimes(
            self.request.user, start_day, start_part, end_day, end_part
        )
        cleaned["start_date"], cleaned["end_date"] = start, end
        self.instance.start_date, self.instance.end_date = start, end
        if not self.instance.user_id:
            self.instance.user = self.request.user
        self.assessment = assess_request(
            self.request.user,
            start,
            end,
            cleaned.get("type_of_leave", LeaveRequestTypes.ANNUAL_LEAVE),
            exclude_pk=self.instance.pk,
        )
        for err in self.assessment.errors:
            self.add_error(None, err)
        if self.assessment.warnings and not cleaned.get("acknowledge") and not self.errors:
            self.needs_acknowledge = True
            self.add_error(
                "acknowledge",
                "Please check the warnings above and tick to confirm.",
            )
        return cleaned

    class Meta:
        model = LeaveRequest
        fields = ("type_of_leave", "notes")


class InviteUserForm(forms.ModelForm):
    invited_email = forms.EmailField(required=True)

    def __init__(self, *args, **kwargs):
        super(InviteUserForm, self).__init__(*args, **kwargs)
        self.helper = FormHelper(self)
        self.helper.form_tag = False
        self.helper.layout = Layout(
            Row(
                Div(
                    FloatingField("invited_email"),
                    css_class="input-group input-group-dynamic",
                ),
            ),
            Div(
                StrictButton(
                    "Invite User", type="submit", css_class="btn btn-primary w-100 mb-3"
                ),
                css_class="button-row d-flex mt-4",
            ),
        )

    def clean_invited_email(self):
        from ..utils import validate_email_domain

        return validate_email_domain(self.cleaned_data.get("invited_email"))

    class Meta:
        model = UserInvitation
        fields = ("invited_email",)


class ChaoticaUserForm(UserCreationForm):
    first_name = forms.CharField(max_length=30, required=True)
    last_name = forms.CharField(max_length=30, required=True)
    email = forms.EmailField(required=True)

    def __init__(self, *args, **kwargs):
        self.invite = kwargs.pop("invite", None)
        super(ChaoticaUserForm, self).__init__(*args, **kwargs)
        self.helper = FormHelper(self)
        if self.invite:
            self.fields["email"].initial = self.invite.invited_email
            self.fields["email"].disabled = True
        self.helper.layout = Layout(
            Row(
                Column(
                    Div(
                        FloatingField("first_name"),
                        css_class="input-group input-group-dynamic",
                    )
                ),
                Column(
                    Div(
                        FloatingField("last_name"),
                        css_class="input-group input-group-dynamic",
                    )
                ),
            ),
            Row(
                Div(
                    FloatingField("email"), css_class="input-group input-group-dynamic"
                ),
            ),
            Row(
                Column(
                    Div(
                        FloatingField("password1"),
                        css_class="input-group input-group-dynamic",
                    )
                ),
                Column(
                    Div(
                        FloatingField("password2"),
                        css_class="input-group input-group-dynamic",
                    )
                ),
            ),
            Div(
                StrictButton(
                    "Create User", type="submit", css_class="btn btn-primary w-100 mb-3"
                ),
                css_class="button-row d-flex mt-4",
            ),
        )

    def clean_email(self):
        from ..utils import validate_email_domain

        email = self.cleaned_data.get("email")
        # When accepting an invite the email is locked to the invited address,
        # which was already domain-checked at invite time, so don't re-block it.
        if self.invite:
            return email
        return validate_email_domain(email)

    class Meta:
        model = User
        fields = ("first_name", "last_name", "email", "password1", "password2")
        widgets = {
            "first_name": forms.TextInput(attrs={"autofocus": True}),
        }


class MergeUserForm(forms.Form):
    user_to_merge = forms.ModelChoiceField(
        queryset=User.objects.filter(),
        required=True,
        widget=s2forms.ModelSelect2Widget(
            attrs={
                "class": "select2-widget",
                "data-minimum-input-length": 3,
                "data-ajax--url": "/autocomplete/users",
                "data-ajax--cache": "true",
                "data-ajax--type": "GET",
            },
            search_fields=[
                "first_name__icontains",
                "last_name__icontains",
                "email__icontains",
            ],
        ),
    )

    def __init__(self, *args, **kwargs):
        super(MergeUserForm, self).__init__(*args, **kwargs)
        self.helper = FormHelper(self)
        self.helper.form_tag = False
        self.helper.layout = Layout(
            Field("user_to_merge", style="width: 100%;"),
        )

    class Meta:
        fields = ("user_to_merge",)


class AssignRoleForm(forms.ModelForm):

    groups = forms.ModelMultipleChoiceField(
        queryset=Group.objects.filter(),
        required=False,
        widget=s2forms.Select2MultipleWidget(
            attrs={
                "class": "select2-widget",
                "data-minimum-input-length": 0,
            },
        ),
    )

    def __init__(self, *args, **kwargs):
        super(AssignRoleForm, self).__init__(*args, **kwargs)
        self.helper = FormHelper(self)
        self.fields["groups"].queryset = Group.objects.filter(
            name__startswith=settings.GLOBAL_GROUP_PREFIX
        )
        self.helper.form_tag = False
        self.helper.layout = Layout(
            Field("groups", style="width: 100%;"),
        )

    class Meta:
        model = User
        fields = ("groups",)


class ProfileForm(forms.Form):

    def __init__(self, *args, **kwargs):
        super(ProfileForm, self).__init__(*args, **kwargs)
        self.helper = FormHelper(self)

    class Meta:
        model = User
        fields = (
            "first_name",
            "last_name",
            "email",
            "notification_email",
            "password1",
            "password2",
        )


class EditProfileForm(forms.ModelForm):

    profile_image = forms.FileField(
        label="Profile Image",
        required=False,
    )

    pref_timezone = forms.ChoiceField(
        choices=[(x, x) for x in pytz.common_timezones],
        widget=s2forms.Select2Widget(),
    )

    languages = forms.ModelMultipleChoiceField(
        queryset=Language.objects.filter(),
        required=False,
        widget=s2forms.ModelSelect2MultipleWidget(
            attrs={
                "class": "select2-widget",
            },
            search_fields=["display_name__icontains", "lang_code__icontains"],
        ),
    )

    manager = forms.ModelChoiceField(
        queryset=User.objects.filter(is_active=True),
        required=False,
        widget=s2forms.ModelSelect2Widget(
            attrs={
                "class": "select2-widget",
                "data-minimum-input-length": 3,
                "data-ajax--url": "/autocomplete/users",
                "data-ajax--cache": "true",
                "data-ajax--type": "GET",
            },
            search_fields=[
                "first_name__icontains",
                "last_name__icontains",
                "email__icontains",
            ],
        ),
    )

    acting_manager = forms.ModelChoiceField(
        queryset=User.objects.filter(is_active=True),
        required=False,
        widget=s2forms.ModelSelect2Widget(
            attrs={
                "class": "select2-widget",
                "data-minimum-input-length": 3,
                "data-ajax--url": "/autocomplete/users",
                "data-ajax--cache": "true",
                "data-ajax--type": "GET",
            },
            search_fields=[
                "first_name__icontains",
                "last_name__icontains",
                "email__icontains",
            ],
        ),
    )

    city = forms.ModelChoiceField(
        queryset=City.objects.all(),
        required=False,
        widget=s2forms.ModelSelect2Widget(
            attrs={
                "class": "select2-widget",
                "data-placeholder": "Type to search for your city...",
                "data-minimum-input-length": "2",
            },
            search_fields=["name__icontains", "search_names__icontains"],
            data_url="/autocomplete/cities",
            data_ajax__cache="true",
            data_ajax__type="GET",
        ),
    )

    def __init__(self, *args, **kwargs):
        self.current_request = kwargs.pop("current_request", None)
        super(EditProfileForm, self).__init__(*args, **kwargs)

        self.fields["city"].widget.label_from_instance = (
            lambda obj: f"{obj.name}, {obj.country.name}"
        )

        if getattr(settings, "CLAMAV_ENABLED", True):
            self.fields["profile_image"].validators.append(validate_file_infection)

        self.helper = FormHelper(self)
        self.helper.form_tag = False
        self.fields["contracted_leave_renewal"].widget = DatePickerInput()
        usr = kwargs.get("instance")
        controlled_fields = [
            "manager",
            "acting_manager",
            "contracted_leave",
            "carry_over_leave",
            "contracted_leave_renewal",
        ]
        for f in controlled_fields:
            self.fields[f].disabled = True

        # Controlled fields (manager(s) and leave allowance) decide who
        # approves this person's leave and how much they get, so only someone
        # who manages them may change them - never the person themselves.
        requester = self.current_request.user if self.current_request else None
        if requester is not None and requester.pk == usr.pk:
            if self.current_request.method == "GET":
                messages.add_message(
                    self.current_request,
                    messages.INFO,
                    "Your manager and leave allowance are set by your manager "
                    "or an admin.",
                )
        elif requester is not None and usr.can_be_managed_by(requester):
            for f in controlled_fields:
                self.fields[f].disabled = False

        self.fields["show_help"].help_text = False
        self.fields["email"].disabled = True

    class Meta:
        model = User
        fields = (
            "first_name",
            "last_name",
            "profile_image",
            "pref_timezone",
            "email",
            "notification_email",
            "phone_number",
            "manager",
            "acting_manager",
            "job_title",
            "alias",
            "city",
            "show_help",
            "country",
            "languages",
            "contracted_leave",
            "carry_over_leave",
            "contracted_leave_renewal",
        )

    def clean(self):
        cleaned = super().clean()
        # Nobody can be their own (acting) manager - it would let them approve
        # their own leave and manage their own record.
        for field in ("manager", "acting_manager"):
            chosen = cleaned.get(field)
            if chosen and self.instance.pk and chosen.pk == self.instance.pk:
                self.add_error(field, "You can't be your own manager.")
        return cleaned

    def clean_profile_image(self):
        profile_image = self.cleaned_data["profile_image"]
        if profile_image:
            try:
                w, h = get_image_dimensions(profile_image)

                # validate dimensions
                max_width = max_height = 1024
                if (w and h) and (w > max_width or h > max_height):
                    self.add_error(
                        "profile_image",
                        "Please use an image that is "
                        "%s x %s pixels or smaller." % (max_width, max_height),
                    )

                # validate content type
                main, sub = profile_image.content_type.split("/")
                if not (main == "image" and sub in ["jpeg", "pjpeg", "gif", "png"]):
                    self.add_error(
                        "profile_image", "Please use a JPEG, GIF or PNG image."
                    )

                # validate file size
                if len(profile_image) > (1024 * 1024 * 2):
                    self.add_error(
                        "profile_image", "Avatar file size may not exceed 2M."
                    )

            except AttributeError:
                """
                Handles case when we are updating the user profile
                and do not supply a new avatar
                """

        return profile_image


class ImportSiteDataForm(forms.Form):
    importFiles = forms.FileField(label="Data")
    importType = forms.ChoiceField(
        choices=[
            ("CSVUserImporter", "User CSV"),
            ("SmartSheetCSVImporter", "SmartSheet Project CSV"),
            ("ResourceManagerUserImporter", "Resource Manager User JSONs"),
            ("ResourceManagerProjectImporter", "Resource Manager Project JSON"),
        ]
    )

    def __init__(self, *args, **kwargs):
        super(ImportSiteDataForm, self).__init__(*args, **kwargs)
        self.helper = FormHelper(self)
        self.helper.form_tag = False
        self.helper.layout = Layout(
            Div(
                Row(
                    Div(
                        Field("importType"), css_class="input-group input-group-dynamic"
                    )
                ),
                Row(
                    Div(
                        Field("importFiles", multiple=True),
                        css_class="input-group input-group-dynamic",
                    )
                ),
                css_class="modal-body pt-3",
            ),
            Div(
                Div(
                    StrictButton(
                        "Import",
                        type="submit",
                        css_class="btn btn-phoenix-warning ms-auto mb-0",
                    ),
                    css_class="button-row d-flex mt-4",
                ),
                css_class="modal-footer",
            ),
        )

    class Meta:
        fields = ("importType", "importFiles")
