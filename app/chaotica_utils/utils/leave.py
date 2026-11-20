"""Annual leave balance and leave-year maths.

A user's leave year runs from their renewal date (``contracted_leave_renewal``;
only its day and month matter) to the day before the next one. Their total for
a year is ``contracted_leave`` plus any ``carry_over_leave`` that applies to
that year (``leave_carry_over_year``). Leave counts towards a year only for the
part of it that falls inside that year, and splits into *taken* (already
happened) and *booked* (approved, still to come) at "now".
"""

import datetime
from dataclasses import dataclass
from decimal import Decimal, ROUND_DOWN

import pytz
from constance import config
from django.utils import timezone

TWO_DP = Decimal("0.01")


def _d(value):
    """Round a day count to 2dp as a Decimal."""
    return Decimal(str(value or 0)).quantize(TWO_DP)


def _with_year(day, year):
    """``day`` moved to ``year``; 29 Feb becomes 28 Feb in non-leap years."""
    try:
        return day.replace(year=year)
    except ValueError:
        return day.replace(year=year, day=28)


def _active_membership(user):
    """The user's first current unit membership, cached on the instance. Uses
    a ``unit_memberships`` prefetch when the caller made one (list pages)."""
    if not hasattr(user, "_leave_membership_cache"):
        membership = None
        if getattr(user, "pk", None):
            for m in user.unit_memberships.all():
                if m.left_date is None:
                    membership = m
                    break
        user._leave_membership_cache = membership
    return user._leave_membership_cache


def working_hours(user):
    """``{"start": time, "end": time}`` of the user's working day (their
    unit's business hours, else 09:00-17:30), cached on the instance."""
    if not hasattr(user, "_leave_hours_cache"):
        unit = getattr(_active_membership(user), "unit", None)
        if unit and unit.businessHours_startTime and unit.businessHours_endTime:
            hours = {"start": unit.businessHours_startTime, "end": unit.businessHours_endTime}
        else:
            hours = {"start": datetime.time(9, 0), "end": datetime.time(17, 30)}
        user._leave_hours_cache = hours
    return user._leave_hours_cache


def user_tz(user):
    """The timezone leave is reckoned in: the user's unit business-hours
    timezone, else their own preference, else the site default. (Leave days
    are working days, which the unit defines; RM imports are unit-local.)
    Cached on the instance."""
    if hasattr(user, "_leave_tz_cache"):
        return user._leave_tz_cache
    tz = timezone.get_default_timezone()
    for name in (
        getattr(getattr(_active_membership(user), "unit", None), "businessHours_timezone", None),
        getattr(user, "pref_timezone", None),
    ):
        if name:
            try:
                tz = pytz.timezone(name)
                break
            except pytz.UnknownTimeZoneError:
                pass
    user._leave_tz_cache = tz
    return tz


def user_today(user):
    return timezone.now().astimezone(user_tz(user)).date()


def leave_year_bounds(user, on=None):
    """(start, end) dates of the leave year containing ``on`` (default today).
    ``end`` is the last day of the year, inclusive."""
    on = on or user_today(user)
    renewal = user.contracted_leave_renewal or datetime.date(2000, 9, 1)
    start = _with_year(renewal, on.year)
    if start > on:
        start = _with_year(renewal, on.year - 1)
    next_start = _with_year(renewal, start.year + 1)
    return start, next_start - datetime.timedelta(days=1)


def _local_midnight(user, day):
    return user_tz(user).localize(datetime.datetime.combine(day, datetime.time.min))


def carry_over_for_year(user, year_start):
    """The carried-over days that apply to the leave year starting ``year_start``.

    With auto-rollover off, carry-over is whatever was entered by hand and
    always applies. With it on, it applies to the year it was rolled into; a
    figure that has never been rolled (``leave_carry_over_year`` empty) was
    entered by hand for the current year."""
    carried = Decimal(str(user.carry_over_leave or 0))
    if not config.LEAVE_AUTO_ROLLOVER:
        return carried
    stamped = user.leave_carry_over_year
    if stamped is None:
        current_start, _ = leave_year_bounds(user)
        return carried if year_start == current_start else Decimal("0")
    return carried if stamped == year_start else Decimal("0")


@dataclass
class LeaveBalance:
    year_start: datetime.date
    year_end: datetime.date
    entitlement: Decimal  # contracted days for the year
    carried_over: Decimal
    taken: Decimal  # approved, already happened
    booked: Decimal  # approved, still to come
    awaiting: Decimal  # requested, not yet decided

    @property
    def total(self):
        return self.entitlement + self.carried_over

    @property
    def remaining(self):
        """Left after approved leave (taken + booked)."""
        return self.total - self.taken - self.booked

    @property
    def available(self):
        """Left once requests awaiting approval are also approved."""
        return self.remaining - self.awaiting

    @property
    def used_pct(self):
        if self.total <= 0:
            return 0
        return min(100, round(float((self.taken + self.booked) / self.total * 100)))

    @property
    def awaiting_pct(self):
        if self.total <= 0:
            return 0
        return min(100 - self.used_pct, round(float(self.awaiting / self.total * 100)))


def leave_balance(user, on=None, year_start=None):
    """The user's :class:`LeaveBalance` for the leave year containing ``on``
    (default today), or the year starting ``year_start``."""
    from ..enums import LeaveRequestTypes

    if year_start is None:
        year_start, year_end = leave_year_bounds(user, on)
    else:
        _, year_end = leave_year_bounds(user, year_start)
    window_start = _local_midnight(user, year_start)
    window_end = _local_midnight(user, year_end + datetime.timedelta(days=1))
    now = min(max(timezone.now(), window_start), window_end)

    taken = booked = awaiting = 0
    for leave in user.leave_records.filter(
        type_of_leave__in=LeaveRequestTypes.COUNT_TOWARDS_LEAVE,
        cancelled=False,
        declined=False,
        start_date__lt=window_end,
        end_date__gt=window_start,
    ):
        if leave.authorised:
            taken += leave.affected_days(window_start, now)
            booked += leave.affected_days(now, window_end)
        else:
            awaiting += leave.affected_days(window_start, window_end)

    return LeaveBalance(
        year_start=year_start,
        year_end=year_end,
        entitlement=_d(user.contracted_leave),
        carried_over=_d(carry_over_for_year(user, year_start)),
        taken=_d(taken),
        booked=_d(booked),
        awaiting=_d(awaiting),
    )


def carry_over_cap():
    """Max days carried into a new year, or None for no cap."""
    cap = config.LEAVE_CARRY_OVER_MAX
    return None if cap is None or cap < 0 else Decimal(str(cap))


def roll_over_user(user, dry_run=False):
    """Roll ``user``'s unused leave into their current leave year if that
    hasn't happened yet. Returns (old, new, year_start) when it rolls, else None.

    The first run for a user only records that their hand-entered carry-over
    belongs to the current year, so nothing entered by hand is overwritten."""
    year_start, _ = leave_year_bounds(user)
    if user.leave_carry_over_year == year_start:
        return None
    old = Decimal(str(user.carry_over_leave or 0))
    if user.leave_carry_over_year is None:
        new = old
    else:
        prev_start, _ = leave_year_bounds(user, year_start - datetime.timedelta(days=1))
        unused = max(leave_balance(user, year_start=prev_start).remaining, Decimal("0"))
        cap = carry_over_cap()
        new = (min(unused, cap) if cap is not None else unused).quantize(
            TWO_DP, rounding=ROUND_DOWN
        )
    if not dry_run:
        type(user).objects.filter(pk=user.pk).update(
            carry_over_leave=new, leave_carry_over_year=year_start
        )
        user.carry_over_leave = new
        user.leave_carry_over_year = year_start
    return old, new, year_start


# ---- Requesting leave --------------------------------------------------------

FULL_DAY, AFTERNOON, MORNING = "full", "pm", "am"


def request_datetimes(user, start_day, start_part, end_day, end_part):
    """Aware (start, end) for a request made in days + halves: a request
    starting in the afternoon begins at midday; one ending in the morning
    finishes at midday (midday = halfway through the working day)."""
    wh = working_hours(user)
    tz = user_tz(user)
    s_min = wh["start"].hour * 60 + wh["start"].minute
    e_min = wh["end"].hour * 60 + wh["end"].minute
    mid = (s_min + e_min) // 2
    midday = datetime.time(mid // 60, mid % 60)
    start_t = midday if start_part == AFTERNOON else wh["start"]
    end_t = midday if end_part == MORNING else wh["end"]
    return (
        tz.localize(datetime.datetime.combine(start_day, start_t)),
        tz.localize(datetime.datetime.combine(end_day, end_t)),
    )


@dataclass
class RequestAssessment:
    """What a prospective request means for the requester and their approver."""

    leave: object  # unsaved LeaveRequest
    days: Decimal
    balance: LeaveBalance  # for the leave year the request starts in
    available_after: Decimal
    approvers: list
    approver_is_fallback: bool
    work_clashes: list
    team_off: list
    errors: list  # block submission
    warnings: list  # need acknowledging


def assess_request(user, start, end, type_of_leave, exclude_pk=None):
    """Check a prospective request. Shared by the form and the live summary so
    what the requester sees before saving is exactly what's enforced."""
    from ..enums import LeaveRequestTypes
    from ..models import LeaveRequest

    leave = LeaveRequest(user=user, start_date=start, end_date=end, type_of_leave=type_of_leave)
    errors, warnings = [], []
    if end <= start:
        errors.append("The leave must end after it starts.")
        days = Decimal("0")
    else:
        days = _d(leave.affected_days())
        if days <= 0:
            errors.append("There are no working days in these dates.")

    overlapping = user.leave_records.filter(
        cancelled=False, declined=False, start_date__lt=end, end_date__gt=start
    )
    if exclude_pk:
        overlapping = overlapping.exclude(pk=exclude_pk)
    for other in overlapping[:3]:
        errors.append(
            f"You already have leave {other.status_label.lower()} for {other.display_range()}."
        )

    start_day = start.astimezone(user_tz(user)).date()
    balance = leave_balance(user, on=start_day)
    counts = type_of_leave in LeaveRequestTypes.COUNT_TOWARDS_LEAVE
    available_after = balance.available - days if counts else balance.available
    if counts and available_after < 0 and not errors:
        msg = (
            f"This needs {days} day(s) but you only have {balance.available} available "
            f"(after requests already awaiting approval)."
        )
        (errors if config.LEAVE_ENFORCE_LIMIT else warnings).append(msg)

    today = user_today(user)
    if start_day < today:
        warnings.append("This starts in the past.")
    elif (start_day - today).days < config.LEAVE_DAYS_NOTICE:
        warnings.append(
            f"This is less than {config.LEAVE_DAYS_NOTICE} days' notice; it will be flagged as late."
        )

    work_clashes = list(leave.overlapping_work_slots()) if end > start else []
    if work_clashes:
        jobs = sorted({str(s.phase) for s in work_clashes if s.phase_id})
        warnings.append(
            "You're scheduled to work during this leave"
            + (f" ({', '.join(jobs[:3])}{'…' if len(jobs) > 3 else ''})" if jobs else "")
            + ". Your scheduler will need to rearrange it."
        )

    managers = user.get_active_managers()
    approvers = list(managers) if managers else list(leave.get_fallback_approvers())

    return RequestAssessment(
        leave=leave,
        days=days,
        balance=balance,
        available_after=available_after,
        approvers=approvers,
        approver_is_fallback=not managers,
        work_clashes=work_clashes,
        team_off=list(leave.overlapping_team_leave()[:8]) if end > start else [],
        errors=errors,
        warnings=warnings,
    )
