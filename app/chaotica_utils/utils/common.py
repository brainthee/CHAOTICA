from ..models import *
from django.conf import settings as django_settings
from decimal import Decimal
from datetime import timedelta, time, timezone, datetime
from uuid import UUID
import re, logging
from datetime import time
from ..enums import GlobalRoles
from django.utils.text import slugify
from menu import MenuItem
from django.conf import settings
from django.core.exceptions import SuspiciousOperation
from django.utils.dateparse import (
    parse_date,
    parse_datetime,
    parse_duration,
    parse_time,
)
from django.utils.timezone import is_aware, make_aware, now
from django.contrib.auth import get_user_model


def get_sentinel_user():
    return get_user_model().objects.get_or_create(email="deleted@chaotica.app")[0]


def can_manage_user(requesting_user, target_user):
    """
    Determines if requesting_user has permission to manage target_user.

    Permission is granted if any of these conditions are met:
    1. requesting_user is the same as target_user (self-management)
    2. requesting_user is the manager or acting_manager of target_user
    3. requesting_user has the "manage_user" guardian permission

    Args:
        requesting_user: The User object requesting to manage another user
        target_user: Either a User object or an email string

    Returns:
        User: User object if requesting_user can manage target_user, None otherwise
    """
    from ..models import User

    # Ensure requesting_user is valid
    if not requesting_user or not requesting_user.is_authenticated:
        return None

    # Convert target_user to a User object if it's an email string
    if isinstance(target_user, str):
        try:
            target_user = User.objects.prefetch_related(
                "unit_memberships",
                "skills",
            ).get(email=target_user)
        except User.DoesNotExist:
            return None  # Target user doesn't exist

    # Ensure target_user is a valid User object
    if not target_user or not isinstance(target_user, User):
        return None

    # Finally, use the model class to ensure consistency
    if target_user.can_be_managed_by(requesting_user):
        return target_user
    else:
        # All conditions failed, return None
        return None


def get_allowed_signup_email_domains():
    """Return the configured allowlist of signup email domains as a lowercase list.

    Reads the ``ALLOWED_SIGNUP_EMAIL_DOMAINS`` constance value (comma separated).
    An empty list means "allow any domain".
    """
    from constance import config

    raw = config.ALLOWED_SIGNUP_EMAIL_DOMAINS or ""
    return [d.strip().lower().lstrip("@") for d in raw.split(",") if d.strip()]


def email_domain_allowed(email):
    """Return True if ``email``'s domain is permitted by the site allowlist.

    A blank allowlist permits any domain (preserving prior behaviour).
    """
    if not email or "@" not in email:
        return False

    allowed = get_allowed_signup_email_domains()
    if not allowed:
        return True

    domain = email.rsplit("@", 1)[1].strip().lower()
    return domain in allowed


def validate_email_domain(email):
    """Raise ``ValidationError`` if ``email``'s domain isn't on the allowlist."""
    from django.core.exceptions import ValidationError

    if not email_domain_allowed(email):
        allowed = get_allowed_signup_email_domains()
        raise ValidationError(
            "Email addresses must use one of the following domains: %s"
            % ", ".join(allowed)
        )
    return email


def get_start_of_week(dt=None):
    """
    Returns the start (Monday) of the current week.
    If a datetime is provided, returns the start of that week instead.

    Args:
        dt (datetime, optional): A datetime object. Defaults to None (uses current date).

    Returns:
        datetime.date: The Monday of the specified week at midnight.
    """
    if dt is None:
        dt = now()

    # Weekday is 0 for Monday, 6 for Sunday in the datetime module
    start_of_week = dt.date() - timedelta(days=dt.weekday())

    return start_of_week


def calculate_percentage(part, whole, decimal_places=1):
    """
    Calculate percentage with specified decimal places.

    Args:
        part (float|int): The partial value
        whole (float|int): The total value
        decimal_places (int, optional): Number of decimal places to round to. Defaults to 1.

    Returns:
        float: The calculated percentage rounded to specified decimal places

    Raises:
        ZeroDivisionError: If whole is zero
        ValueError: If decimal_places is negative
    """
    if whole == 0:
        raise ZeroDivisionError("Cannot calculate percentage with zero total")

    if decimal_places < 0:
        raise ValueError("Decimal places must be non-negative")

    try:
        percentage = (part / whole) * 100
        return round(percentage, decimal_places)
    except TypeError:
        raise TypeError("Part and whole must be numeric values")


class NoColorFormatter(logging.Formatter):
    """
    Log formatter that strips terminal colour
    escape codes from the log message.
    """

    # Regex for ANSI colour codes
    ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")

    def format(self, record):
        """Return logger message with terminal escapes removed."""
        return "%s %s %s" % (
            datetime.strftime(now(), "%Y-%m-%d %H:%M:%S"),
            re.sub(self.ANSI_RE, "", record.levelname),
            record.msg,
        )


def unique_slug_generator(instance, value=None):
    """Creates a unique slug

    Args:
        instance (_type_): _description_
        value (_type_, optional): _description_. Defaults to None.

    Returns:
        _type_: _description_
    """
    slug = slugify(value)
    Klass = instance.__class__
    # Keep the slug within the field's max_length, else a long name (e.g. a
    # category+skill slug) overflows the column on insert. Reserve room for the
    # uniqueness suffix and trim trailing hyphens left by truncation.
    try:
        max_length = Klass._meta.get_field("slug").max_length or 50
    except Exception:
        max_length = 50
    slug = slug[:max_length].rstrip("-")
    new_slug = slug
    numb = 1
    while Klass.objects.filter(slug=new_slug).exists():
        suffix = "-{num}".format(num=numb)
        new_slug = "{slug}{suffix}".format(
            slug=slug[: max_length - len(suffix)].rstrip("-"), suffix=suffix
        )
        numb += 1
    return new_slug


class RoleMenuItem(MenuItem):
    """Custom MenuItem that checks permissions based on the view associated
    with a URL"""

    def check(self, request):
        if self.requiredRole and request.user.is_authenticated:
            if self.requiredRole == "*":
                self.visible = request.user.groups.filter().exists()
            else:
                self.visible = request.user.groups.filter(
                    name=settings.GLOBAL_GROUP_PREFIX
                    + GlobalRoles.CHOICES[self.requiredRole][1]
                ).exists()
        else:
            self.visible = False


class PermMenuItem(MenuItem):
    """Custom MenuItem that checks permissions based on the view associated
    with a URL"""

    def check(self, request):
        if self.perm and request.user.is_authenticated:
            self.visible = request.user.has_perm(self.perm)
        else:
            self.visible = False


class GroupMenuItem(MenuItem):
    """A grouping (sub-menu) header that has no page of its own — it only holds
    children. Visible when the signed-in user can see at least one child: pass
    ``perms`` (visible if the user holds ANY of them) and/or ``visible_check``
    (a ``request -> bool`` callable OR'd with the perms). ``always`` makes it
    visible to any authenticated user (use when a child is unrestricted).

    Keep each group's ``perms``/``visible_check`` in step with its children's
    own checks so the group never shows with nothing inside it (there is no
    reliable auto-hide for empty groups without ``MENU_HIDE_EMPTY``, which would
    also hide ordinary leaf items)."""

    def check(self, request):
        if not request.user.is_authenticated:
            self.visible = False
            return
        if getattr(self, "always", False):
            self.visible = True
            return
        perms = getattr(self, "perms", None) or []
        ok = any(request.user.has_perm(p) for p in perms)
        extra = getattr(self, "visible_check", None)
        if not ok and callable(extra):
            ok = bool(extra(request))
        self.visible = ok


def group_permissions(perm_qs):
    """Group a ``Permission`` queryset by ``app_label · model`` for display.

    Returns an ``OrderedDict`` keyed by ``"{app_label} · {model}"`` mapping to a
    list of ``{"codename", "name"}`` dicts, sorted by group then permission name.
    Used by the read-only permissions-visibility views to render humanised,
    grouped permission lists.
    """
    from collections import OrderedDict

    grouped = OrderedDict()
    perms = perm_qs.select_related("content_type").order_by(
        "content_type__app_label", "content_type__model", "name"
    )
    for perm in perms:
        ct = perm.content_type
        key = "{app} · {model}".format(app=ct.app_label, model=ct.model)
        grouped.setdefault(key, []).append(
            {"codename": perm.codename, "name": perm.name}
        )
    return grouped


def clean_fullcalendar_datetime(date):
    # FullCalendar sends ISO 8601 strings like:
    #   2023-10-23T00:00:00+01:00
    #   2023-10-30T00:00:00.000Z
    if date is None:
        return None
    try:
        ret = parse_datetime(date)
        if ret is None:
            # parse_datetime failed — log and fall back to the original regex approach
            logging.getLogger(__name__).warning(
                "parse_datetime failed for: %r, falling back to regex", date
            )
            datetime_pattern = re.compile(r"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})")
            match = datetime_pattern.search(date)
            if not match:
                raise ValueError("Unparseable datetime")
            ret = datetime.strptime(match.group(), "%Y-%m-%dT%H:%M:%S")
        if not is_aware(ret):
            ret = make_aware(ret)
        return ret
    except (ValueError, AttributeError):
        raise SuspiciousOperation()


def clean_int(value):
    """
    Tries to convert the value to an int and raises SuspiciousOperation if it fails
    """
    if value == None or value == "":
        return None
    try:
        return int(value)
    except ValueError:
        raise SuspiciousOperation()


def clean_date(value):
    """
    Tries to convert the value to a Date and raises SuspiciousOperation if it fails
    """
    if value == None:
        return None
    try:
        return parse_date(value)
    except ValueError:
        raise SuspiciousOperation()


def clean_datetime(value):
    """
    Tries to convert the value to a DateTime and raises SuspiciousOperation if it fails
    """
    if value == None:
        return None
    try:
        ret = parse_datetime(value)
        if ret is None:  # not a datetime at all (parse_datetime doesn't raise)
            raise SuspiciousOperation()
        if not is_aware(ret):
            ret = make_aware(ret)
        return ret
    except ValueError:
        raise SuspiciousOperation()


def make_datetime_tzaware(value, tzinfo=timezone.utc):
    """
    Makes the DateTime TZ aware and raises SuspiciousOperation if it fails
    """
    if value == None:
        return None
    try:
        if not is_aware(value):
            value = make_aware(value, timezone=tzinfo)
        return value
    except ValueError:
        raise SuspiciousOperation()


def clean_time(value):
    """
    Tries to convert the value to a Time and raises SuspiciousOperation if it fails
    """
    if value == None:
        return None
    try:
        return parse_time(value)
    except ValueError:
        raise SuspiciousOperation()


def clean_duration(value):
    """
    Tries to convert the value to a Duration and raises SuspiciousOperation if it fails
    """
    if value == None:
        return None
    try:
        return parse_duration(value)
    except ValueError:
        raise SuspiciousOperation()


def datetime_startofday(dte):
    return make_datetime_tzaware(datetime.combine(dte, time.min))


def datetime_endofday(dte):
    return make_datetime_tzaware(datetime.combine(dte, time.max))


def is_valid_uuid(uuid_to_test, version=4):
    """
    Check if uuid_to_test is a valid UUID.

     Parameters
    ----------
    uuid_to_test : str
    version : {1, 2, 3, 4}

     Returns
    -------
    `True` if uuid_to_test is a valid UUID, otherwise `False`.

     Examples
    --------
    >>> is_valid_uuid('c9bf9e57-1685-4c89-bafb-ff5af830be8a')
    True
    >>> is_valid_uuid('c9bf9e58')
    False
    """

    try:
        uuid_obj = UUID(uuid_to_test, version=version)
    except ValueError:
        return False
    return str(uuid_obj) == uuid_to_test


def ext_reverse(reversed_url):
    return "{}://{}{}".format(
        django_settings.SITE_PROTO, django_settings.SITE_DOMAIN, reversed_url
    )


def is_ajax(request):
    return request.META.get("HTTP_X_REQUESTED_WITH") == "XMLHttpRequest"


def last_day_of_month(any_day):
    # The day 28 exists in every month. 4 days later, it's always next month
    next_month = any_day.replace(day=28) + timedelta(days=4)
    # subtracting the number of the current day brings us back one month
    return next_month - timedelta(days=next_month.day)


def get_week(day=None):
    if not day:
        day = now()
    start = day - timedelta(days=day.weekday())
    end = start + timedelta(days=6)
    return {"start": start, "end": end}


def can_manage_job_level(requesting_user, target_user):
    """
    Determines if requesting_user can manage job levels for target_user.

    Job level management permission is granted if:
    1. requesting_user is the manager or acting_manager of target_user
    2. target_user has no manager AND requesting_user is the same as target_user
    3. requesting_user is staff/superuser

    Args:
        requesting_user: The User object requesting to manage job level
        target_user: The User object whose job level is being managed

    Returns:
        bool: True if requesting_user can manage target_user's job level
    """
    from ..models import User

    # Ensure requesting_user is valid
    if not requesting_user or not requesting_user.is_authenticated:
        return False

    # Convert target_user to User object if it's an email string
    if isinstance(target_user, str):
        try:
            target_user = User.objects.get(email=target_user)
        except User.DoesNotExist:
            return False

    # Staff/superuser can manage anyone's job level
    if requesting_user.is_staff or requesting_user.is_superuser:
        return True

    # Manager or acting manager can manage their reports' job levels
    if (
        target_user.manager == requesting_user
        or target_user.acting_manager == requesting_user
    ):
        return True

    # Users can manage their own job level only if they have no manager
    if (
        requesting_user == target_user
        and not target_user.manager
        and not target_user.acting_manager
    ):
        return True

    return False


def can_manage_user_lcr(requesting_user, target_user):
    """Determine if ``requesting_user`` may view/manage ``target_user``'s loaded
    cost rate (LCR).

    Loaded cost rates are gated by the ``jobtracker.can_view_loaded_costs``
    permission (the same rule the Operations → Loaded Cost Rates page uses). This is the
    finance boundary — deliberately *not* the same as ``manage_user``/manager,
    so profile-editing rights never leak into cost-rate access. Granted if:

    1. requesting_user is a superuser, or holds the permission globally
       (model-level, e.g. via a finance group); or
    2. the target belongs to at least one active org-unit and requesting_user
       holds ``can_view_loaded_costs`` on *every* such unit (so you can only set
       the LCR of people entirely within your finance remit).

    Self-service is intentionally excluded — a person cannot set their own LCR
    (superusers excepted).
    """
    from ..models import User

    if not requesting_user or not requesting_user.is_authenticated:
        return False
    if isinstance(target_user, str):
        try:
            target_user = User.objects.get(email=target_user)
        except User.DoesNotExist:
            return False

    if requesting_user.is_superuser:
        return True
    if target_user.pk == requesting_user.pk:
        return False
    # Global (model-level) grant — a finance admin who can see all costs.
    if requesting_user.has_perm("jobtracker.can_view_loaded_costs"):
        return True

    memberships = list(
        target_user.unit_memberships.filter(left_date__isnull=True).select_related(
            "unit"
        )
    )
    if not memberships:
        return False
    return all(
        requesting_user.has_perm("jobtracker.can_view_loaded_costs", ms.unit)
        for ms in memberships
    )


def slots_to_days(slots, hours_in_day, filter_fn=None):
    """Sum a list of timeslots into whole days, optionally filtered.

    Shared by the framework detail view and ``Project.get_stats`` so the
    day-summing behaviour stays identical in one place. Honours a
    pre-computed ``_cached_hours`` attribute (set once per slot by the caller)
    to avoid re-running :meth:`TimeSlot.get_business_hours` for every filter
    pass over the same slots.
    """
    total = Decimal()
    for s in slots:
        if filter_fn is None or filter_fn(s):
            total += s._cached_hours if hasattr(s, "_cached_hours") else s.get_business_hours()
    return round(total / hours_in_day, 1) if hours_in_day else 0
