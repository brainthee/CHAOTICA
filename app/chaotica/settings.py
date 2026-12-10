from pathlib import Path
import os
import sys
import sentry_sdk
from sentry_sdk.integrations.django import DjangoIntegration
from dotenv import load_dotenv
import datetime
import base64
from csp.constants import SELF, UNSAFE_INLINE, UNSAFE_EVAL, NONCE


load_dotenv()

# Build paths inside the project like this: BASE_DIR / 'subdir'.
BASE_DIR = Path(__file__).resolve().parent.parent

DEBUG = int(os.environ.get("DEBUG", default=0))

DJANGO_ENV = os.environ.get("DJANGO_ENV", default="Dev")
DJANGO_VERSION = os.environ.get("DJANGO_VERSION", default="bleeding-edge")

SENTRY_BACKEND_DSN = os.environ.get("SENTRY_BACKEND_DSN", default=None)
SENTRY_FRONTEND_DSN = os.environ.get("SENTRY_FRONTEND_DSN", default=None)

def env_bool(name, default=False):
    """A boolean env var: "1"/"true"/"yes"/"on" (any case) are True, anything
    else set is False. (``bool()`` of the raw string makes "false" truthy.)"""
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


DEMO_ENV = env_bool("DEMO_ENV")
DEMO_USER = os.environ.get("DEMO_USER", default=None)
DEMO_PASS = os.environ.get("DEMO_PASS", default=None)
DEMO_RESET_TIME = os.environ.get("DEMO_RESET_TIME", default="00:00")


def _sentry_before_send(event, hint):
    """Drop benign scanner/bot noise before it becomes a Sentry issue.

    Malformed requests (e.g. a junk Host header from a vulnerability scanner)
    raise SuspiciousOperation, which Django already answers with a 400. These
    aren't actionable and would otherwise dominate the issue list.
    """
    from django.core.exceptions import SuspiciousOperation

    exc_info = hint.get("exc_info")
    if exc_info:
        exc = exc_info[1]
        if isinstance(exc, SuspiciousOperation):
            return None
    return event


# Test runs must never report to Sentry: a local .env DSN otherwise turns every
# deliberately-raised test exception (e.g. mocked ValueError("boom")) into an issue.
TESTING = len(sys.argv) > 1 and sys.argv[1] == "test" or "pytest" in sys.modules

if SENTRY_BACKEND_DSN and not TESTING:
    sentry_sdk.init(
        dsn=SENTRY_BACKEND_DSN,
        integrations=[DjangoIntegration()],
        send_default_pii=True,
        environment=DJANGO_ENV,
        traces_sample_rate=float(os.environ.get("SENTRY_TRACES_SAMPLE_RATE", 0.1)),
        profiles_sample_rate=float(os.environ.get("SENTRY_PROFILES_SAMPLE_RATE", 0.1)),
        before_send=_sentry_before_send,
    )


SECRET_KEY = os.environ.get(
    "SECRET_KEY",
    default="this-aint-secure-honest-f7r-nrel3@s^c5gl!%l8-i)eeea++xm_(qpl+!=$1$_40nh=ym",
)

HEALTH_CHECK_API_KEY = os.environ.get(
    "HEALTH_CHECK_API_KEY",
    default="health-check-api-key-change-in-production",
)

SITE_DOMAIN = os.environ.get("SITE_DOMAIN", default="127.0.0.1:8000")
SITE_PROTO = os.environ.get("SITE_PROTO", default="http")

# These 4 options should not be set in dev envs
if DJANGO_ENV != "Dev":
    CSRF_COOKIE_SECURE = env_bool("CSRF_COOKIE_SECURE", default=True)
    CSRF_COOKIE_SAMESITE = os.environ.get("CSRF_COOKIE_SAMESITE", default="None")
    SESSION_COOKIE_SAMESITE = os.environ.get("SESSION_COOKIE_SAMESITE", default="None")
    SESSION_COOKIE_SECURE = env_bool("SESSION_COOKIE_SECURE", default=True)
SESSION_EXPIRE_AT_BROWSER_CLOSE = env_bool(
    "SESSION_EXPIRE_AT_BROWSER_CLOSE", default=True
)
SESSION_COOKIE_AGE = int(os.environ.get("SESSION_COOKIE_AGE", default=60 * 60 * 12))

MAXMIND_LICENSE_KEY = os.environ.get("MAXMIND_LICENSE_KEY", default="")
GEOIP_PATH = os.environ.get("GEOIP_PATH", default="/tmp/geoip")

AUTH_ADFS = {
    "AUDIENCE": os.environ.get("ADFS_CLIENT_ID", default="xx"),
    "CLIENT_ID": os.environ.get("ADFS_CLIENT_ID", default="xx"),
    "CLIENT_SECRET": os.environ.get("ADFS_CLIENT_SECRET", default="xx"),
    "CLAIM_MAPPING": {"first_name": "given_name", "last_name": "family_name"},
    "GROUPS_CLAIM": None,
    "MIRROR_GROUPS": False,
    # "USERNAME_CLAIM": {"email": "upn"},
    "USERNAME_CLAIM": "upn",
    "TENANT_ID": os.environ.get("ADFS_TENANT_ID", default="xx"),
    "RELYING_PARTY_ID": os.environ.get("ADFS_CLIENT_ID", default="xx"),
    "LOGIN_EXEMPT_URLS": [
        "quote",
        "password_reset",
        "reset",
    ],
}

EMAIL_BACKEND = os.environ.get(
    "EMAIL_BACKEND", default="django.core.mail.backends.console.EmailBackend"
)
EMAIL_HOST = os.environ.get("EMAIL_HOST", default="localhost")
EMAIL_HOST_USER = os.environ.get("EMAIL_HOST_USER", default="user")
EMAIL_HOST_PASSWORD = os.environ.get("EMAIL_HOST_PASSWORD", default="Hunter2")
EMAIL_PORT = os.environ.get("EMAIL_PORT", default=25)
EMAIL_USE_SSL = os.environ.get("EMAIL_USE_SSL", default=False)
EMAIL_USE_TLS = os.environ.get("EMAIL_USE_TLS", default=True)
DEFAULT_FROM_EMAIL = os.environ.get(
    "DEFAULT_FROM_EMAIL", default="CHAOTICA <notifications@chaotica.app>"
)

# Development on CHAOTICA started on this day (in a private repo)
# CHAOTICA_BIRTHDAY = datetime.date(2023, 8, 4)
CHAOTICA_BIRTHDAY = datetime.date(2023, 6, 21)

GLOBAL_GROUP_PREFIX = "Global: "

DATA_UPLOAD_MAX_NUMBER_FILES = 10000
DATA_UPLOAD_MAX_NUMBER_FIELDS = 10000

DEFAULT_HOURS_IN_DAY = os.environ.get("DEFAULT_HOURS_IN_DAY", default=7.5)

CONSTANCE_CONFIG = {
    # Feature Flags
    "EMAIL_ENABLED": (
        False,
        "Despite email configuration - should we send emails?",
    ),
    "ADFS_ENABLED": (
        False,
        "Should we allow ADFS login? Ensure there is a valid configuration!",
    ),
    "ADFS_AUTO_LOGIN": (
        False,
        "Should we auto redirect to ADFS login? Ensure there is a valid configuration!",
    ),
    "SSO_GRANT_DEFAULT_ROLE": (
        False,
        "Give people who sign in with SSO the default 'User' site role when they "
        "have no site role yet. Off = an admin assigns their site role (until "
        "then they reach only the units and jobs their unit roles give them).",
    ),
    "REGISTRATION_ENABLED": (True, "Should we allow self-registration?"),
    "LOCAL_LOGIN_ENABLED": (True, "Should we allow logging in via local user?"),
    "API_OAUTH2_ENABLED": (
        False,
        "Let registered apps (Settings → Connected Apps) sign people in with "
        "OAuth2 to use the API",
    ),
    # Support
    "SUPPORT_DOC_URL": ("https://docs.chaotica.app/en/latest/", "URL to Documentation"),
    "SUPPORT_MAILBOX": (
        "https://github.com/brainthee/CHAOTICA/issues",
        "URL to request support",
    ),
    "SUPPORT_ISSUES": ("https://github.com/brainthee/CHAOTICA/issues", "URL to issues"),
    # Invite
    "INVITE_ENABLED": (True, "Should we allow inviting users?"),
    "USER_INVITE_EXPIRY": (7, "How long until invites expire"),
    "ALLOWED_SIGNUP_EMAIL_DOMAINS": (
        "",
        "Comma-separated email domains allowed to be added/registered (e.g. accenture.com). Blank = allow any domain.",
    ),
    # Skills refresher
    "SKILLS_REVIEW_DAYS": (
        31,
        "How many days we should prompt users to review their skills",
    ),
    "PROFILE_REVIEW_DAYS": (
        182,
        "How many days we should prompt users to review their profile",
    ),
    # Service categories
    "SERVICE_CATEGORY_RESTRICT_TO_UNITS": (
        False,
        "Reserve a service category to the org units that offer it: a job can "
        "only use services in categories its unit offers, uncategorised "
        "services, or categories no unit has claimed. Off = categories only "
        "group and order services.",
    ),
    "UNIT_SILOS_ENABLED": (
        False,
        "Enforce unit silos and restricted clients: work in a siloed unit "
        "category is shown only inside it (Busy to everyone else), and a "
        "restricted client is hidden from people not involved with it. Off = "
        "categories only group units.",
    ),
    # Phase ID settings
    "JOB_ID_START": (2500, "Where to start Job IDs"),
    # 'PHASE_ID_START': (1, 'Where Phase IDs start'),
    "PROJECT_ID_START": (9000, "Where to start Project IDs"),
    # Deliverable field labels — the underlying DB fields (linkDeliverable /
    # linkReportData / linkTechData) are unchanged; these only relabel them in the UI.
    "PHASE_LABEL_DELIVERABLE": (
        "Link to Deliverable",
        "UI label for the phase 'linkDeliverable' field",
    ),
    "PHASE_LABEL_REPORT_DATA": (
        "Link to Report Data",
        "UI label for the phase 'linkReportData' field",
    ),
    "PHASE_LABEL_TECH_DATA": (
        "Link to Technical Data",
        "UI label for the phase 'linkTechData' field",
    ),
    # Notification Settings
    "PRECHECK_LATE_HOURS": (
        24,
        "How many hours before sending another late Prechecks notficiation",
    ),
    "TQA_LATE_HOURS": (
        24,
        "How many hours before sending another late to TQA notficiation",
    ),
    "PQA_LATE_HOURS": (
        24,
        "How many hours before sending another late to PQA notficiation",
    ),
    "DELIVERY_LATE_HOURS": (
        24,
        "How many hours before sending another late to Delivery notficiation",
    ),
    # Stale alarms: work that has stopped moving rather than running late.
    "STALE_PHASE_DAYS": (
        30,
        "Days a Schedule Tentative to In Progress phase can go with no status change "
        "and no recent or future bookings before it's flagged as stalled (and its "
        "late reminders stop). Also how overdue a never-booked Pending Scheduling "
        "phase must be to be flagged.",
    ),
    "STALE_POSTPONED_DAYS": (
        90,
        "Days a phase can stay Postponed (blocking its job from completing) before "
        "it's flagged as stale.",
    ),
    "STALE_JOB_DAYS": (
        180,
        "Days a job can sit in Draft, scoping or scope sign-off without a status "
        "change before it's flagged as dormant.",
    ),
    # Default days to TQA/PQA/Delivery
    "DAYS_TO_TQA": (
        0,
        "How many days after the last testing/reporting slot should a job be due to TQA.",
    ),
    "DAYS_TO_PQA": (
        5,
        "How many days after the last testing/reporting slot should a job be due to PQA.",
    ),
    "DAYS_TO_DELIVERY": (
        7,
        "How many days after the last testing/reporting slot should a job be due to Delivery.",
    ),
    # Work settings
    "DEFAULT_HOURS_IN_DAY": (7.5, "Default hours in a work day"),
    "SUPPORT_PREMIUM_DEFAULT": (
        8.0,
        "Default % of a job's revenue reserved for the support-team pool (fallback when no unit/job value is set).",
    ),
    "TIMESHEET_PERIOD_START_DAYS": (
        "1,15",
        "Days of the month that timesheet periods start on (comma-separated). "
        "E.g. '1,15' = two periods per month: 1st–14th and 15th–end of month. "
        "'1' = whole-month periods. Drives the period navigation on the billing-codes page.",
    ),
    "BILLING_DUPLICATE_CODE_POLICY": (
        "split",
        "How to attribute a day's hours when it maps to more than one billing code. "
        "split = divide hours evenly across the codes (day totals match real hours); "
        "stack = each code gets the full day's hours; "
        "prefer_newest / prefer_oldest = give the whole day to a single code by assignment date.",
        "duplicate_code_policy",
    ),
    "SITE_DATE_FORMAT": (
        "d/m/Y",
        "Display format for date pickers, in flatpickr tokens (d=day, m=month, "
        "Y=4-digit year). Default 'd/m/Y' = DD/MM/YYYY. Django-rendered dates "
        "follow the LANGUAGE_CODE setting instead.",
    ),
    # Schedule thresholds (% of scoped time scheduled)
    "SCHEDULE_THRESHOLD_SUCCESS": (
        90,
        "Minimum % scheduled to show as green (fully scheduled)",
    ),
    "SCHEDULE_THRESHOLD_INFO": (
        50,
        "Minimum % scheduled to show as blue (partially scheduled)",
    ),
    "DEFAULT_WORKING_DAYS": (
        "[1, 2, 3, 4, 5]",
        "An int array with the numbers equaling the day of the week. Sunday == 0, Monday == 1 etc",
    ),
    "LEAVE_DAYS_NOTICE": (14, "How many days notice for Annual Leave submissions?"),
    "LEAVE_HISTORY_MONTHS": (
        3,
        "How many months of past leave to show on the manage leave page",
    ),
    "LEAVE_ENFORCE_LIMIT": (False, "Should leave be prevented if over balance?"),
    "LEAVE_AUTO_ROLLOVER": (
        True,
        "Carry unused annual leave into each new leave year (worked out live from the previous year's leave). Off: the hand-entered carry-over applies every year",
    ),
    "LEAVE_CARRY_OVER_MAX": (
        5,
        "Most days of unused leave carried into a new leave year. 0 = no carry-over, -1 = no cap",
    ),
    "LEAVE_FALLBACK_APPROVER": (
        "",
        "Email of the person who gets leave requests when the requester has no manager, unit lead or unit Manager",
    ),
    # Theme/Look settings
    "SNOW_ENABLED": (False, "Should it snow?"),
    "CHRISTMAS_LIGHTS_ENABLED": (False, "Show Christmas Lights at the top?"),
    "CHRISTMAS_TREE_ENABLED": (
        False,
        "Show Christmas Tree as animation rather than normal one for scheduler?",
    ),
    "KONAMI_ENABLED": (True, "Should the Konami easter-egg be enabled?"),
    "EASTEREGG_GAMES_ENABLED": (
        False,
        "Enable stress-relief game easter eggs (DOM Destroyer, Schedule Blaster, Rage Quit)?",
    ),
    "FAKE_HONEYPOT_ENABLED": (
        True,
        "Serve a fake 'web shell' honeypot at commonly-scanned URLs (e.g. /shell.php). Looks vulnerable, is completely inert, and rickrolls on the second command.",
    ),
    "ENTROPY_METER_ENABLED": (
        False,
        "Show the hidden 'entropy meter' — a subtle chaos-level artifact in the footer that reveals a breakdown of your overdue/at-risk work when clicked.",
    ),
    # Site Notice
    "SITE_NOTICE_ENABLED": (False, "Show a site wide notice"),
    "SITE_NOTICE_MSG": ("", "Message to display across the site"),
    "SITE_NOTICE_COLOUR": (
        "primary",
        "Select the alert colour of the site notice",
        "notice_colour",
    ),
    # Schedule Colours
    "SCHEDULE_SHADE_AVAILABLE": (
        True,
        "Shade days in the schedule when a person is available "
        "(a working day for them, and not on leave or a public holiday)",
    ),
    "SCHEDULE_COLOR_AVAILABLE": (
        "#8BC34A",
        "Colour used to shade available days in the schedule",
        "colour_picker",
    ),
    "SCHEDULE_COLOR_UNAVAILABLE": (
        "#F44336",
        "Colour to show available in the schedule",
        "colour_picker",
    ),
    "SCHEDULE_COLOR_INTERNAL": (
        "#FFC107",
        "Colour to show available in the schedule",
        "colour_picker",
    ),
    "SCHEDULE_COLOR_PROJECT": (
        "#9C27B0",
        "Colour to show available in the schedule",
        "colour_picker",
    ),
    "SCHEDULE_COLOR_PHASE": (
        "#A3E1FF",
        "Colour to show available in the schedule",
        "colour_picker",
    ),
    "SCHEDULE_COLOR_PHASE_CONFIRMED": (
        "#239DFF",
        "Colour to show available in the schedule",
        "colour_picker",
    ),
    "SCHEDULE_COLOR_PHASE_AWAY": (
        "#FFBCA9",
        "Colour to show available in the schedule",
        "colour_picker",
    ),
    "SCHEDULE_COLOR_PHASE_CONFIRMED_AWAY": (
        "#FF5722",
        "Colour to show available in the schedule",
        "colour_picker",
    ),
    "SCHEDULE_COLOR_COMMENT": (
        "#cbd0dd",
        "Colour to show comments",
        "colour_picker",
    ),
    # Notification boxes
    "NOTIFICATION_POOL_SCOPING_EMAIL_RCPTS": (
        "",
        "Additional email recipients for Scoping Pool",
    ),
    "NOTIFICATION_POOL_SCHEDULING_EMAIL_RCPTS": (
        "",
        "Additional email recipients for Scheduling Pool",
    ),
    "NOTIFICATION_POOL_TQA_EMAIL_RCPTS": (
        "",
        "Additional email recipients for TQA Pool",
    ),
    "NOTIFICATION_POOL_PQA_EMAIL_RCPTS": (
        "",
        "Additional email recipients for PQA Pool",
    ),
    # ResourceManager Integration
    "RM_SYNC_ENABLED": (False, "Should RM Synchronisation be enabled"),
    "RM_SYNC_READ_ONLY": (
        False,
        "Block ALL writes (POST/PUT/DELETE) to the RM API. Reads still work. "
        "Set this on non-production instances that point at a production RM token so "
        "they can pull/preview without ever modifying RM.",
    ),
    "RM_SYNC_API_TOKEN": ("", "Developer API Token"),
    "RM_SYNC_API_SITE": ("https://api.rm.smartsheet.com", "Domain of RM API"),
    "RM_WARNING_MSG": (
        "This project is managed via CHAOTICA.",
        "Warning message to display in project descriptions.",
    ),
    "RM_SYNC_STALE_TIMEOUT": (60, "Amount of minutes before a sync task is stale"),
    "RM_SYNC_PULL_ENABLED": (
        False,
        "Enable inbound RM → CHAOTICA sync for users whose direction is set to PULL.",
    ),
    "RM_SYNC_PULL_LOOKBACK_DAYS": (
        0,
        "How many days of PAST RM schedule to pull (inbound). 0 = today onwards "
        "only (default). Set to e.g. 365 to import the last year of history. "
        "Larger values import more data and, for authoritative PULL records, "
        "widen the window in which stale slots are reconciled.",
    ),
    "RM_SYNC_PULL_LOOKAHEAD_DAYS": (
        365,
        "How many days of FUTURE RM schedule to pull (inbound), counting from "
        "today. Default 365.",
    ),
    "RM_SYNC_DOMAIN_REWRITE": (
        False,
        "Rewrite legacy email domains (accenture.com/contextis.com → cyberdefense.global) "
        "when matching/creating RM users. Off by default; a migration artefact.",
    ),
    "MAINTENANCE_MODE": (False, "Toggle maintenance mode"),
    # Calendar Feed settings
    "CALENDAR_FEED_ENABLED": (
        True,
        "Enable the calendar feed (iCal) for users to subscribe to their schedule",
    ),
    "CALENDAR_FAMILY_FEED_ENABLED": (
        True,
        "Enable the family-friendly calendar feed showing only location/status",
    ),
}

CONSTANCE_BACKEND = "constance.backends.database.DatabaseBackend"
CONSTANCE_IGNORE_ADMIN_VERSION_CHECK = True
CONSTANCE_ADDITIONAL_FIELDS = {
    "image_field": ["django.forms.ImageField", {}],
    "colour_picker": [
        "django.forms.CharField",
        {
            "widget": "colorfield.widgets.ColorWidget",
        },
    ],
    "notice_colour": [
        "django.forms.fields.ChoiceField",
        {
            "widget": "django.forms.Select",
            "choices": (
                ("primary", "Primary"),
                ("secondary", "Secondary"),
                ("info", "Info"),
                ("success", "Success"),
                ("danger", "Danger"),
                ("warning", "Warning"),
            ),
        },
    ],
    "duplicate_code_policy": [
        "django.forms.fields.ChoiceField",
        {
            "widget": "django.forms.Select",
            "choices": (
                ("split", "Split evenly across codes"),
                ("stack", "Stack (each code gets full hours)"),
                ("prefer_newest", "Prefer newest assignment"),
                ("prefer_oldest", "Prefer oldest assignment"),
            ),
        },
    ],
}

# Cities Light Configuration
# The default download/cache dir lives inside site-packages, which the
# unprivileged app user can't write to. Point it at a writable location
# (override with CITIES_LIGHT_DATA_DIR for a mounted volume).
CITIES_LIGHT_DATA_DIR = os.environ.get(
    "CITIES_LIGHT_DATA_DIR", os.path.join(BASE_DIR, "cities_light_data")
)
CITIES_LIGHT_TRANSLATION_LANGUAGES = ["en"]
CITIES_LIGHT_INCLUDE_COUNTRIES = [
    "GB",
    "US",
    "CA",
    "AU",
    "DE",
    "FR",
    "NL",
    "BE",
    "IE",
    "IT",
    "ES",
]
CITIES_LIGHT_INCLUDE_CITY_TYPES = [
    "PPL",
    "PPLA",
    "PPLA2",
    "PPLA3",
    "PPLA4",
    "PPLC",
    "PPLF",
    "PPLG",
    "PPLL",
    "PPLR",
    "PPLS",
    "STLMT",
]


AUTHENTICATION_BACKENDS = (
    "django.contrib.auth.backends.ModelBackend",
    "guardian.backends.ObjectPermissionBackend",
    "django_auth_adfs.backend.AdfsAuthCodeBackend",
)

GUARDIAN_RAISE_403 = False
GUARDIAN_RENDER_403 = True
GUARDIAN_TEMPLATE_403 = "403.html"

AUTH_USER_MODEL = "chaotica_utils.User"
LOGIN_URL = "/auth/login/"
LOGIN_REDIRECT_URL = "/"
LOGOUT_REDIRECT_URL = "/"
CRISPY_ALLOWED_TEMPLATE_PACKS = "bootstrap5"
CRISPY_TEMPLATE_PACK = "bootstrap5"

# Twilio
TWILIO_ACC = os.environ.get("TWILIO_ACC", default="Hunter2")
TWILIO_TOKEN = os.environ.get("TWILIO_TOKEN", default="Hunter2")
TWILIO_SERVICESID = os.environ.get("TWILIO_SERVICESID", default="Hunter2")

# Application definition
DEFAULT_APPS = [
    # daphne must be first so it overrides the runserver command with the ASGI
    # server (needed for the scheduler's live WebSocket delta updates).
    "daphne",
    # Have to add these here as they must be loaded in before everything else
    "django.contrib.admin",
    "django.contrib.admindocs",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    # "django.contrib.sessions",
    "qsessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.humanize",
]
THIRD_PARTY_APPS = [
    "django_select2",
    "colorfield",
    "constance",
    "django_auth_adfs",
    "menu",
    "widget_tweaks",
    "guardian",
    "django_clamav",
    "crispy_forms",
    "crispy_bootstrap5",
    "django_bleach",
    "django_fsm",
    "phonenumber_field",
    "simple_history",
    "rest_framework",
    "rest_framework.authtoken",
    "drf_spectacular",
    "django_filters",
    "rest_framework_datatables",
    "impersonate",
    "import_export",
    "explorer",
    "bootstrap_datepicker_plus",
    "location_field.apps.DefaultConfig",
    "storages",
    "django_cron",
    "dbbackup",  # django-dbbackup
    "corsheaders",
    "csp",
    "cities_light",  # City database for location validation
    "channels",  # ASGI / WebSockets for live scheduler updates
    "oauth2_provider",  # OAuth2 sign-in for separate clients (API_OAUTH2_ENABLED)
]
LOCAL_APPS = [
    "chaotica_utils",
    "jobtracker",
    "reporting",
    "notifications",
    "dashboard",
    "rm_sync",
    "qa_reviews",
]

INSTALLED_APPS = DEFAULT_APPS + THIRD_PARTY_APPS + LOCAL_APPS

if DEBUG:
    INSTALLED_APPS += [
        "debug_toolbar",
    ]

# Which HTML tags are allowed
BLEACH_ALLOWED_TAGS = [
    "p",
    "s",
    "span",
    "b",
    "i",
    "u",
    "em",
    "strong",
    "a",
    "ul",
    "li",
    "ol",
    "br",
    "img",
    "div",
    "table",
    "tr",
    "td",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
]
# Which HTML attributes are allowed
BLEACH_ALLOWED_ATTRIBUTES = ["href", "title", "style", "src"]
# Which CSS properties are allowed in 'style' attributes (assuming style is
# an allowed attribute)
BLEACH_ALLOWED_STYLES = [
    "font-family",
    "text-align",
    "font-weight",
    "text-decoration",
    "font-variant",
    "width",
    "height",
]
# Which protocols (and pseudo-protocols) are allowed in 'src' attributes
# (assuming src is an allowed attribute)
BLEACH_ALLOWED_PROTOCOLS = ["http", "https", "data"]
BOOTSTRAP_DATEPICKER_PLUS = {
    # Same-origin static path; the absolute URL is finalised from STATIC_URL below
    # (an absolute http://SITE_DOMAIN/... here is cross-origin and gets CORB-blocked
    # whenever the running host/port differs from SITE_DOMAIN).
    "app_static_url": "/static/vendors/bootstrap_datepicker_plus/",
    "options": {
        "allowInputToggle": True,
    },
    "variant_options": {
        "date": {
            "format": "YYYY-MM-DD",
        },
    },
}
DJANGO_CRON_DELETE_LOGS_OLDER_THAN = 14
DJANGO_CRON_LOCK_BACKEND = "django_cron.backends.lock.file.FileLock"
CRON_CLASSES = [
    "notifications.tasks.task_send_email_notifications",
    "chaotica_utils.tasks.task_clean_historical_records",
    "chaotica_utils.tasks.ClearExpiredOAuthTokens",
    "chaotica_utils.tasks.task_sync_global_permissions",
    "chaotica_utils.tasks.task_sync_role_permissions_to_default",
    "chaotica_utils.tasks.task_sync_role_permissions",
    "chaotica_utils.tasks.task_backup_site",
    "chaotica_utils.tasks.ProcessManualBackupJobs",
    "chaotica_utils.tasks.CleanupOldBackups",
    "chaotica_utils.tasks.task_leave_rollover",
    "jobtracker.tasks.task_progress_workflows",
    "jobtracker.tasks.task_fire_job_notifications",
    "jobtracker.tasks.task_fire_onboarding_reminders",
    "jobtracker.tasks.task_check_qualification_expiry",
    "rm_sync.tasks.task_sync_rm_schedule",
    "reporting.tasks.task_send_scheduled_reports",
    "reporting.tasks.ProcessReportRuns",
    "reporting.tasks.CleanupOldReportRuns",
]

REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": (
        "rest_framework.authentication.TokenAuthentication",
        "rest_framework.authentication.SessionAuthentication",
    ),
    "DEFAULT_RENDERER_CLASSES": (
        "rest_framework.renderers.JSONRenderer",
        "rest_framework.renderers.BrowsableAPIRenderer",
        "rest_framework_datatables.renderers.DatatablesRenderer",
    ),
    "DEFAULT_PERMISSION_CLASSES": ("rest_framework.permissions.IsAuthenticated",),
    "DEFAULT_FILTER_BACKENDS": (
        "rest_framework_datatables.filters.DatatablesFilterBackend",
    ),
    "DEFAULT_PAGINATION_CLASS": "rest_framework_datatables.pagination.DatatablesPageNumberPagination",
    # 'PAGE_SIZE': 50
    # NOTE: the datatables renderer/filter/pagination above are globals the legacy
    # `/api/` DataTables feeds depend on. The versioned `/api/v1/` API deliberately
    # overrides them per-view (see jobtracker/api/v1/base.py) so it emits clean JSON
    # without disturbing the UI feeds. Only DEFAULT_SCHEMA_CLASS is added here.
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
    # Rates only; throttle classes are attached to /api/v1/ views (base.py),
    # never globally, so the legacy UI feeds are unthrottled.
    "DEFAULT_THROTTLE_RATES": {
        "anon": os.environ.get("API_THROTTLE_ANON", default="60/min"),
        "user": os.environ.get("API_THROTTLE_USER", default="600/min"),
        "auth_token": os.environ.get("API_THROTTLE_AUTH_TOKEN", default="10/min"),
    },
    # Reverse proxies in front of Django (nginx / load balancer). Throttles key
    # anonymous clients on the X-Forwarded-For entry this many hops from the
    # right; unset, DRF would trust the whole (client-spoofable) header.
    "NUM_PROXIES": int(os.environ.get("API_NUM_PROXIES", default=1)),
}

# OAuth2 provider (django-oauth-toolkit) for /api/v1/ clients such as LCARS:
# authorization code + PKCE (S256) only, short access tokens, rotating
# single-use refresh tokens. Apps are registered on the Settings page.
OAUTH2_PROVIDER = {
    "PKCE_REQUIRED": True,
    "SCOPES": {"read": "Read your CHAOTICA data", "write": "Make changes for you"},
    "DEFAULT_SCOPES": ["read"],
    "ACCESS_TOKEN_EXPIRE_SECONDS": 60 * 60,
    "AUTHORIZATION_CODE_EXPIRE_SECONDS": 60,
    "ROTATE_REFRESH_TOKEN": True,
    "REFRESH_TOKEN_REUSE_PROTECTION": True,
    "REFRESH_TOKEN_EXPIRE_SECONDS": 30 * 24 * 60 * 60,
    "ALLOWED_REDIRECT_URI_SCHEMES": ["https"]
    + (["http"] if DJANGO_ENV == "Dev" else []),
    "OIDC_ENABLED": False,
    # RFC 9700 (OAuth 2.0 security BCP): reject implicit/password grants and
    # plain PKCE, hash stored tokens, keep tokens out of query strings, send
    # `iss` on authorization responses.
    "COMPLIANT_BCP_RFC9700_IMPLICIT_GRANT": True,
    "COMPLIANT_BCP_RFC9700_PASSWORD_GRANT": True,
    "COMPLIANT_BCP_RFC9700_PKCE_METHOD": True,
    "COMPLIANT_BCP_RFC9700_PKCE_REQUIRED": True,
    "COMPLIANT_BCP_RFC9700_ACCESS_TOKEN_TRANSPORT": True,
    "COMPLIANT_BCP_RFC9700_AUTHZ_RESPONSE_ISS": True,
    "COMPLIANT_BCP_RFC9700_TOKEN_STORAGE": True,
    "COMPLIANT_BCP_RFC9700_REFRESH_TOKEN": True,
    "COMPLIANT_BCP_RFC9700_REDIRECT_URI_SCHEME": True,
    "COMPLIANT_BCP_RFC9700_REDIRECT_URI_MATCHING": True,
}

# OpenAPI schema / docs (drf-spectacular) for the versioned `/api/v1/` API.
SPECTACULAR_SETTINGS = {
    "TITLE": "CHAOTICA API",
    "DESCRIPTION": "Read-only REST API for CHAOTICA engagement lifecycle data.",
    "VERSION": "1.0.0",
    "SERVE_INCLUDE_SCHEMA": False,
    "SERVE_PERMISSIONS": [
        "jobtracker.api.v1.permissions.MaintenanceModePermission",
        "rest_framework.permissions.IsAuthenticated",
    ],
    # The legacy datatables viewsets aren't part of the documented API surface;
    # restrict schema generation to the versioned namespace.
    "SERVERS": [{"url": "/api/v1"}],
    "PREPROCESSING_HOOKS": [
        "jobtracker.api.v1.schema.exclude_non_v1_endpoints",
    ],
    # OAuth2 (authorization code + PKCE) for API clients; see OAUTH2_PROVIDER.
    "OAUTH2_FLOWS": ["authorizationCode"],
    "OAUTH2_AUTHORIZATION_URL": "/o/authorize/",
    "OAUTH2_TOKEN_URL": "/o/token/",
    "OAUTH2_REFRESH_URL": "/o/token/",
    "OAUTH2_SCOPES": {"read": "Read your CHAOTICA data", "write": "Make changes for you"},
    "SWAGGER_UI_OAUTH2_CONFIG": {"usePkceWithAuthorizationCodeGrant": True},
    "ENUM_NAME_OVERRIDES": {
        "JobStatusEnum": "jobtracker.enums.JobStatuses.CHOICES",
        "PhaseStatusEnum": "jobtracker.enums.PhaseStatuses.CHOICES",
        "ProjectStatusEnum": "jobtracker.enums.ProjectStatuses.CHOICES",
        "QualificationStatusEnum": "jobtracker.enums.QualificationStatus.CHOICES",
    },
}

SESSION_ENGINE = "qsessions.backends.db"
MIDDLEWARE = [
    "chaotica_utils.middleware.HealthCheckMiddleware",
    "chaotica_utils.middleware.SessionMiddleware",
    # Must run before Security/CommonMiddleware so request.user exists even when
    # a request is rejected early (e.g. bad Host header) and an error page renders.
    "chaotica_utils.middleware.EnsureUserMiddleware",
    "corsheaders.middleware.CorsMiddleware",
    "csp.middleware.CSPMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    # 'django.middleware.cache.UpdateCacheMiddleware',
    # 'django.middleware.cache.FetchFromCacheMiddleware',
    # 'django.middleware.common.CommonMiddleware',
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    # Deny by default: a signed-out request reaches only views marked
    # @login_not_required (see the middleware's docstring).
    "chaotica_utils.middleware.signin.SignInRequiredMiddleware",
    "jobtracker.restricted_clients.RestrictedClientMiddleware",
    # Converts login_required's 302->login into a 401 JSON for AJAX requests so
    # expired-session XHRs surface a clear message instead of an opaque parse error.
    "chaotica_utils.middleware.AjaxLoginRedirect401Middleware",
    "chaotica_utils.middleware.CurrentUserMiddleware",  # Must be after AuthenticationMiddleware
    "chaotica_utils.middleware.TimezoneMiddleware",  # Must be after AuthenticationMiddleware
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "simple_history.middleware.HistoryRequestMiddleware",
    "impersonate.middleware.ImpersonateMiddleware",
    "chaotica_utils.middleware.common.OAuthGateMiddleware",
    "chaotica_utils.middleware.NewInstallMiddleware",
    "chaotica_utils.middleware.MaintenanceModeMiddleware",
]

if DEBUG:
    MIDDLEWARE.insert(0, "debug_toolbar.middleware.DebugToolbarMiddleware")

# The Templates panel keeps a pformat'd copy of every render's context, which
# grows with (renders x context size): a Billing Codes page with ~300 support
# rows used >6GB and froze the dev machine. Off by default (toggle it on from
# the toolbar when needed); the other two are the toolbar's own defaults.
DEBUG_TOOLBAR_CONFIG = {
    "DISABLE_PANELS": {
        "debug_toolbar.panels.profiling.ProfilingPanel",
        "debug_toolbar.panels.redirects.RedirectsPanel",
        "debug_toolbar.panels.templates.TemplatesPanel",
    },
}

# CACHE_MIDDLEWARE_ALIAS  = ' ' # cache alias
CACHE_MIDDLEWARE_SECONDS = 600  # number of seconds each page should be cached.
CACHE_MIDDLEWARE_KEY_PREFIX = ""  # name of site if multiple sites are used

ROOT_URLCONF = "chaotica.urls"

INTERNAL_IPS = [
    "127.0.0.1",
]

# django-impersonate: superusers only (the package default lets any is_staff
# user impersonate). Sessions are audited via chaotica_utils.signals.
IMPERSONATE = {
    "REQUIRE_SUPERUSER": True,
}

# Additional security settings
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")  # If behind HTTPS proxy
USE_X_FORWARDED_HOST = env_bool("USE_X_FORWARDED_HOST", default=True)
USE_X_FORWARDED_PORT = env_bool("USE_X_FORWARDED_PORT", default=True)
ALLOWED_HOSTS = os.environ.get("DJANGO_ALLOWED_HOSTS", default="* web").split(" ")
# Space-separated full origins, e.g. "https://demo.chaotica.app". Optional: without
# it CSRF relies on the proxy passing X-Forwarded-Proto: https through untouched.
CSRF_TRUSTED_ORIGINS = os.environ.get("CSRF_TRUSTED_ORIGINS", default="").split()

# Define trusted proxy networks
# Only requests from these IPs/networks will have their forwarded headers trusted
TRUSTED_PROXIES = [
    "10.0.0.0/8",  # Private network where load balancer might be
    "172.16.0.0/12",  # Private network
    "192.168.0.0/16",  # Private network
    "127.0.0.1/32",  # Localhost
    # Add specific proxy/load balancer IPs here:
    # '203.0.113.0/24',    # Example: CDN/proxy network
    # '198.51.100.1/32',   # Example: specific proxy server
]

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [os.path.join(BASE_DIR, "templates")],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "constance.context_processors.config",
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.template.context_processors.static",
                "django.template.context_processors.media",
                "csp.context_processors.nonce",
                "chaotica_utils.context_processors.defaults",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION = "chaotica.wsgi.application"
ASGI_APPLICATION = "chaotica.asgi.application"

# Channels layer — backs the per-scope groups the scheduler broadcasts deltas to.
# Uses a separate Redis db from the cache (db 1) to keep pub/sub isolated.
CHANNELS_REDIS_URL = os.environ.get(
    "CHANNELS_REDIS_URL", default="redis://127.0.0.1:6379/2"
)
CHANNEL_LAYERS = {
    "default": {
        "BACKEND": "channels_redis.core.RedisChannelLayer",
        "CONFIG": {
            "hosts": [CHANNELS_REDIS_URL],
        },
    },
}
if TESTING:
    # Keep test broadcasts off the dev server's (and other runs') channels.
    CHANNEL_LAYERS["default"]["CONFIG"]["prefix"] = f"asgi-test-{os.getpid()}"


# Database
# https://docs.djangoproject.com/en/4.2/ref/settings/#databases

if not os.environ.get("SQL_ENGINE", None):
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": os.path.join(BASE_DIR, "db.sqlite3"),
            "OPTIONS": {
                "timeout": 20,
            },
        }
    }
else:
    sql_engine = os.environ.get("SQL_ENGINE", "django.db.backends.sqlite3")
    db_options = {}

    # Use the full utf8mb4 charset on MySQL/MariaDB so 4-byte characters
    # (e.g. emoji) can be stored. Plain "utf8" is an alias for utf8mb3 and
    # silently rejects them. (Ignored by other backends, which reject the key.)
    if "mysql" in sql_engine:
        db_options["charset"] = "utf8mb4"

    if os.environ.get("RDS_TLS_USE", False):
        db_options["ssl"] = {
            "ca": os.environ.get("RDS_TLS_CA_PATH", "/app/ca-cert.pem")
        }

    DATABASES = {
        "default": {
            "ENGINE": sql_engine,
            "NAME": os.environ.get("RDS_DB_NAME", os.path.join(BASE_DIR, "db.sqlite3")),
            "USER": os.environ.get("RDS_USERNAME", "root"),
            "PASSWORD": os.environ.get("RDS_PASSWORD", "chaoticadb1"),
            "HOST": os.environ.get("RDS_HOSTNAME", "127.0.0.1"),
            "PORT": os.environ.get("RDS_PORT", "13306"),
            "OPTIONS": db_options,
        }
    }


CACHES = {
    "default": {
        "BACKEND": "django_redis.cache.RedisCache",
        "LOCATION": "redis://127.0.0.1:6379/1",
        "OPTIONS": {
            "CLIENT_CLASS": "django_redis.client.DefaultClient",
            "IGNORE_EXCEPTIONS": True,  # This is crucial for preventing 50x errors
            "CONNECTION_POOL_KWARGS": {  # This syntax works with django-redis
                "max_connections": 50,
                "retry_on_timeout": True,
                "socket_connect_timeout": 5,
                "socket_timeout": 5,
            },
            "PICKLE_VERSION": -1,
        },
    }
}
if TESTING:
    # Concurrent test runs (and dev servers) on this machine share the Redis
    # db above; a per-run prefix keeps throttle counters, constance values and
    # cached flags from leaking between them.
    CACHES["default"]["KEY_PREFIX"] = f"test-{os.getpid()}"
    # Tests create a lot of users; the real hasher is deliberately slow.
    PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]

# Parallel runs (manage.py test --parallel N) keep each worker's cache apart.
TEST_RUNNER = "chaotica.test_runner.ChaoticaTestRunner"
CONSTANCE_DATABASE_CACHE_BACKEND = "default"


# Password validation
# https://docs.djangoproject.com/en/4.2/ref/settings/#auth-password-validators

AUTH_PASSWORD_VALIDATORS = [
    {
        "NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.CommonPasswordValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.NumericPasswordValidator",
    },
]


# Internationalization
# https://docs.djangoproject.com/en/4.2/topics/i18n/

# Central locale control for all Django-rendered dates/numbers. en-gb gives
# DD/MM/YYYY everywhere Django localises a date (tables, labels, form inputs).
# Override with the LANGUAGE_CODE env var if a different locale is ever needed.
LANGUAGE_CODE = os.environ.get("LANGUAGE_CODE", default="en-gb")
TIME_ZONE = os.environ.get("TZ", default="UTC")
USE_I18N = True
USE_L10N = True
USE_TZ = True

# Backups
DBBACKUP_CLEANUP_KEEP = os.environ.get("DBBACKUP_CLEANUP_KEEP", default=60)
DBBACKUP_CLEANUP_KEEP_MEDIA = os.environ.get("DBBACKUP_CLEANUP_KEEP_MEDIA", default=60)

DBBACKUP_ENABLED = os.environ.get("DBBACKUP_ENABLED", default=False)
if DBBACKUP_ENABLED == "1" or DBBACKUP_ENABLED:
    DBBACKUP_STORAGE = os.environ.get(
        "DBBACKUP_STORAGE", default="django.core.files.storage.FileSystemStorage"
    )
    if "FileSystemStorage" in DBBACKUP_STORAGE:
        DBBACKUP_STORAGE_OPTIONS = {
            "location": os.environ.get("DBBACKUP_FS_LOCATION", default="")
        }
    if "S3Boto3Storage" in DBBACKUP_STORAGE:
        DBBACKUP_STORAGE_OPTIONS = {
            "access_key": os.environ.get("DBBACKUP_S3_AKEY", default=""),
            "secret_key": os.environ.get("DBBACKUP_S3_SKEY", default=""),
            "bucket_name": os.environ.get("DBBACKUP_S3_BUCKET_NAME", default=""),
            "default_acl": os.environ.get("DBBACKUP_S3_DEFAULT_ACL", default=""),
        }

# Static files (CSS, JavaScript, Images)
# https://docs.djangoproject.com/en/4.2/howto/static-files/
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}


STATICFILES_LOCATION = "static"
MEDIAFILES_LOCATION = "media"
TINYMCE_JS_URL = "vendors/tinymce/tinymce.min.js"

STATIC_BACKEND = "django.contrib.staticfiles.storage.StaticFilesStorage"
MEDIA_BACKEND = "django.core.files.storage.FileSystemStorage"
USE_S3 = os.environ.get("USE_S3", default=False)
AWS_S3_CUSTOM_DOMAIN = os.getenv("AWS_S3_CUSTOM_DOMAIN", None)

if USE_S3 == "1" or USE_S3:
    STATIC_BACKEND = "storages.backends.s3.S3Storage"
    MEDIA_BACKEND = "storages.backends.s3.S3Storage"
    DEFAULT_S3_STORAGE_OPTIONS = {
        "access_key": os.getenv("AWS_STORAGE_ACCESS_KEY_ID"),
        "secret_key": os.getenv("AWS_STORAGE_SECRET_ACCESS_KEY"),
        "bucket_name": os.getenv("AWS_STORAGE_BUCKET_NAME"),
        # "AWS_S3_SIGNATURE_VERSION": "s3v4",
        # "AWS_S3_OBJECT_PARAMETERS": {"CacheControl": "max-age=86400"},
    }

    if AWS_S3_CUSTOM_DOMAIN:
        # Use CloudFront
        DEFAULT_S3_STORAGE_OPTIONS["custom_domain"] = AWS_S3_CUSTOM_DOMAIN
        DEFAULT_S3_STORAGE_OPTIONS["cloudfront_key"] = base64.b64decode(
            os.environ.get("AWS_CLOUDFRONT_KEY", None)
        )
        DEFAULT_S3_STORAGE_OPTIONS["cloudfront_key_id"] = os.environ.get(
            "AWS_CLOUDFRONT_KEY_ID", None
        )
        MEDIA_BACKEND = "chaotica.custom_storages.MediaStorage"
        STATIC_BACKEND = "chaotica.custom_storages.StaticStorage"
    else:
        # Use S3 directly
        DEFAULT_S3_STORAGE_OPTIONS["custom_domain"] = (
            f'{os.getenv("AWS_STORAGE_BUCKET_NAME")}.s3.amazonaws.com'
        )

    MEDIA_URL = f'https://{DEFAULT_S3_STORAGE_OPTIONS["custom_domain"]}/media/'
    STATIC_URL = f'https://{DEFAULT_S3_STORAGE_OPTIONS["custom_domain"]}/static/'

    STORAGES = {
        "default": {
            "BACKEND": STATIC_BACKEND,
            "OPTIONS": {
                # add or override options defined in default
                **DEFAULT_S3_STORAGE_OPTIONS,
                # "default_acl": "public-read",
                "file_overwrite": True,
            },
        },
        "public_media": {
            "BACKEND": MEDIA_BACKEND,
            "OPTIONS": {
                "location": "media",
            },
        },
        "staticfiles": {
            "BACKEND": "storages.backends.s3.S3Storage",
            "OPTIONS": {
                # add or override options defined in default
                **DEFAULT_S3_STORAGE_OPTIONS,
                "location": "static",
            },
        },
    }
else:
    AWS_S3_CUSTOM_DOMAIN = ""
    MEDIA_URL = "/media/"
    MEDIA_ROOT = os.path.join(BASE_DIR, "mediafiles")
    STATIC_URL = "/static/"
    STATIC_ROOT = os.path.join(BASE_DIR, "staticfiles")

STATICFILES_DIRS = (os.path.join(BASE_DIR, "static"),)

# Point the datepicker widget at the same static origin the rest of the app uses
# (dev: /static/, prod: the S3/CDN domain) so its JS/CSS aren't CORB-blocked.
BOOTSTRAP_DATEPICKER_PLUS["app_static_url"] = (
    f"{STATIC_URL}vendors/bootstrap_datepicker_plus/"
)


# Cross-origin access is limited to the versioned API (and, from A8, the OAuth2
# token endpoints) for explicitly listed origins. Never with credentials:
# session cookies are SameSite=None in production, so a credentialed CORS grant
# would let a listed origin act as the signed-in user.
CORS_ALLOW_ALL_ORIGINS = False
CORS_ALLOWED_ORIGINS = os.environ.get("CORS_ALLOWED_ORIGINS", default="").split()
CORS_URLS_REGEX = r"^/(api/v1/|o/(token|revoke_token)/)"
CORS_ALLOW_CREDENTIALS = False

CONTENT_SECURITY_POLICY = {
    "EXCLUDE_URL_PREFIXES": ["/excluded-path/"],
    "DIRECTIVES": {
        "default-src": [
            # FFS
            "*",
            SELF,
            # NONCE,
            # "{}".format(AWS_S3_CUSTOM_DOMAIN),
            # "https://cdnjs.cloudflare.com",
            # "https://*.fontawesome.com",
            UNSAFE_EVAL,
            UNSAFE_INLINE,
            "data:",
            "blob:",
        ],
        "upgrade-insecure-requests": True,
    },
}

# Default primary key field type
# https://docs.djangoproject.com/en/4.2/ref/settings/#default-auto-field

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# Explorer SQL
# Should setup readonly DB roles ideally for this...
# EXPLORER_CONNECTIONS = { 'Default': 'readonly' }
# EXPLORER_DEFAULT_CONNECTION = 'readonly'
EXPLORER_CONNECTIONS = {"Default": "default"}
EXPLORER_DEFAULT_CONNECTION = "default"
EXPLORER_SQL_BLACKLIST = (
    # DML
    "COMMIT",
    "DELETE",
    "INSERT",
    "MERGE",
    "REPLACE",
    "ROLLBACK",
    "SET",
    "START",
    "UPDATE",
    "UPSERT",
    # DDL
    "ALTER",
    "CREATE",
    "DROP",
    "RENAME",
    "TRUNCATE",
    # DCL
    "GRANT",
    "REVOKE",
)
EXPLORER_PERMISSION_VIEW = lambda r: r.user.is_superuser
EXPLORER_PERMISSION_CHANGE = lambda r: r.user.is_superuser
EXPLORER_DATA_EXPORTERS = [
    ("csv", "explorer.exporters.CSVExporter"),
    ("excel", "explorer.exporters.ExcelExporter"),
    ("json", "explorer.exporters.JSONExporter"),
]

# NB: env vars arrive as strings, so a plain os.environ.get("CLAMAV_ENABLED")
# returns "0" — which is truthy — when the deployment sets CLAMAV_ENABLED=0.
# That silently *enabled* the scanner in prod and 500'd file uploads against a
# non-existent clamd socket (Sentry CHAOTICA-VG). Parse to a real bool.
CLAMAV_ENABLED = str(os.environ.get("CLAMAV_ENABLED", "")).strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
CLAMAV_UNIX_SOCKET = os.environ.get(
    "CLAMAV_UNIX_SOCKET", default="/var/run/clamav/clamd.ctl"
)
CLAMAV_USE_TCP = str(os.environ.get("CLAMAV_USE_TCP", "")).strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
CLAMAV_TCP_PORT = os.environ.get("CLAMAV_TCP_PORT", default=3310)
CLAMAV_TCP_ADDR = os.environ.get("CLAMAV_TCP_ADDR", default="127.0.0.1")
