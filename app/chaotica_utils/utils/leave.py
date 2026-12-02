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
from django.conf import settings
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
            # Lowest pk of the current ones, so a multi-unit person's timezone
            # and hours don't depend on prefetch / query order.
            current = [m for m in user.unit_memberships.all() if m.left_date is None]
            membership = min(current, key=lambda m: m.pk) if current else None
        user._leave_membership_cache = membership
    return user._leave_membership_cache


def working_hours(user):
    """``{"start": time, "end": time}`` of the user's working day (their
    unit's business hours, else 09:00-17:30), cached on the instance."""
    if not hasattr(user, "_leave_hours_cache"):
        unit = getattr(_active_membership(user), "unit", None)
        hours = {"start": datetime.time(9, 0), "end": datetime.time(17, 30)}
        # Overnight shifts (end before start) aren't supported by the day
        # counting, which would go negative: use the default day instead.
        if (
            unit
            and unit.businessHours_startTime
            and unit.businessHours_endTime
            and unit.businessHours_endTime > unit.businessHours_startTime
        ):
            hours = {"start": unit.businessHours_startTime, "end": unit.businessHours_endTime}
        hours["days"] = _working_weekdays(getattr(unit, "businessHours_days", None) if unit else None)
        user._leave_hours_cache = hours
    return user._leave_hours_cache


def _working_weekdays(unit_days):
    """Python weekdays (Mon=0) the unit works, from ``businessHours_days``.
    Accepts both conventions in use (Sunday as 0 or 7); Mon-Fri if unset."""
    from .utilisation import _normalise_working_days

    days = {(int(d) - 1) % 7 for d in _normalise_working_days(unit_days) if str(d).lstrip("-").isdigit()}
    return frozenset(days) if days else frozenset(range(5))


def non_working_weekdays(user):
    """Python weekdays (Mon=0) that aren't working days for ``user``."""
    return sorted(set(range(7)) - working_hours(user)["days"])


def user_holidays(user):
    """``{date: reason}`` of public holidays that aren't counted as leave for
    ``user``: those recorded under Manage Holidays for their country, plus
    global (country-less) ones. Regions aren't applied: the recorded list is
    curated, so what's there is what counts. Cached on the instance."""
    if not hasattr(user, "_leave_holidays_cache"):
        from django.db.models import Q
        from ..models import Holiday

        q = Q(country__isnull=True) | Q(country="")  # no country = everyone (as prime_holidays)
        if getattr(user, "country", None):
            q |= Q(country=user.country)
        user._leave_holidays_cache = dict(
            Holiday.objects.filter(q).order_by("date").values_list("date", "reason")
        )
    return user._leave_holidays_cache


def prime_holidays(users):
    """Fill ``user_holidays``' cache for many users with one query (list pages)."""
    from collections import defaultdict
    from django.db.models import Q
    from ..models import Holiday

    users = [u for u in users if not hasattr(u, "_leave_holidays_cache")]
    if not users:
        return
    countries = {str(u.country) for u in users if getattr(u, "country", None)}
    shared, by_country = {}, defaultdict(dict)
    for country, day, reason in (
        Holiday.objects.filter(Q(country__isnull=True) | Q(country="") | Q(country__in=countries))
        .order_by("date")
        .values_list("country", "date", "reason")
    ):
        (by_country[str(country)] if country else shared)[day] = reason
    for u in users:
        hols = dict(shared)
        if getattr(u, "country", None):
            hols.update(by_country.get(str(u.country), {}))
        u._leave_holidays_cache = hols


def user_tz(user):
    """The timezone leave is reckoned in: the user's unit business-hours
    timezone, else their own preference, else the site default. (Leave days
    are working days, which the unit defines; RM imports are unit-local.)
    Cached on the instance."""
    if hasattr(user, "_leave_tz_cache"):
        return user._leave_tz_cache
    # pytz throughout (callers .localize()); Django's default is a ZoneInfo.
    tz = pytz.timezone(settings.TIME_ZONE)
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


def opening_year(user):
    """Start of the leave year the hand-entered ``carry_over_leave`` applies
    to: the year containing ``leave_carry_over_year`` (so it survives a moved
    renewal date), or the current year until one is recorded."""
    pinned = user.leave_carry_over_year
    return leave_year_bounds(user, pinned)[0] if pinned else leave_year_bounds(user)[0]


def carry_over_for_year(user, year_start):
    """The carried-over days that apply to the leave year starting ``year_start``.

    With automatic rollover off, the hand-entered figure applies every year.
    With it on, the hand-entered figure is the *opening* carry-over for its
    year (:func:`opening_year`); each later year carries the previous year's
    unused days, capped by LEAVE_CARRY_OVER_MAX, worked out live from the
    leave records (so late changes to last year's leave flow through).
    Earlier years carry nothing. Memoised on the instance."""
    carried = Decimal(str(user.carry_over_leave or 0))
    if not config.LEAVE_AUTO_ROLLOVER:
        return carried
    opening = opening_year(user)
    if year_start < opening:
        return Decimal("0")
    if year_start == opening:
        return carried
    cache = user.__dict__.setdefault("_leave_carry_cache", {})
    if year_start not in cache:
        prev_start, _ = leave_year_bounds(user, year_start - datetime.timedelta(days=1))
        unused = max(leave_balance(user, year_start=prev_start).remaining, Decimal("0"))
        cap = carry_over_cap()
        cache[year_start] = (min(unused, cap) if cap is not None else unused).quantize(
            TWO_DP, rounding=ROUND_DOWN
        )
    return cache[year_start]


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
    # "Taken" means days before today, so it stays in whole / half days
    # rather than ticking through the working day.
    now = min(max(_local_midnight(user, user_today(user)), window_start), window_end)

    taken = booked = awaiting = 0
    for leave in user.leave_records.filter(
        type_of_leave__in=LeaveRequestTypes.COUNT_TOWARDS_LEAVE,
        cancelled=False,
        declined=False,
        start_date__lt=window_end,
        end_date__gt=window_start,
    ):
        if leave.authorised:
            # booked = this year's share - taken, so the two always add up to
            # the leave's days (rounding each slice separately could drift).
            share = _d(leave.affected_days(window_start, window_end))
            done = _d(leave.affected_days(window_start, now))
            taken += done
            booked += share - done
        elif leave.end_date > timezone.now():
            # Undecided requests hold days only until they're over; one
            # nobody decided before its dates passed no longer reserves any.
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


def record_opening_year(user, dry_run=False):
    """Pin a user's hand-entered carry-over to their current leave year if it
    isn't pinned yet (otherwise it would apply afresh to every new year).
    Returns the year start when it records one, else None."""
    if user.leave_carry_over_year is not None:
        return None
    year_start, _ = leave_year_bounds(user)
    if not dry_run:
        type(user).objects.filter(pk=user.pk).update(leave_carry_over_year=year_start)
        user.leave_carry_over_year = year_start
    return year_start


# ---- Requesting leave --------------------------------------------------------

FULL_DAY, AFTERNOON, MORNING = "full", "pm", "am"


def request_datetimes(user, start_day, start_part, end_day, end_part):
    """Aware (start, end) for a request made in days + halves (midday =
    halfway through the working day).

    - One day: ``start_part`` says which part (full / morning / afternoon).
      For older callers, a full ``start_part`` with a morning ``end_part``
      still means the morning.
    - Several days: an afternoon ``start_part`` starts at midday on the first
      day; a morning ``end_part`` finishes at midday on the last."""
    wh = working_hours(user)
    tz = user_tz(user)
    s_min = wh["start"].hour * 60 + wh["start"].minute
    e_min = wh["end"].hour * 60 + wh["end"].minute
    mid = (s_min + e_min) // 2
    midday = datetime.time(mid // 60, mid % 60)
    if start_day == end_day:
        part = start_part if start_part != FULL_DAY else (end_part or FULL_DAY)
        start_t = midday if part == AFTERNOON else wh["start"]
        end_t = midday if part == MORNING else wh["end"]
    else:
        start_t = midday if start_part == AFTERNOON else wh["start"]
        end_t = midday if end_part == MORNING else wh["end"]
    return (
        tz.localize(datetime.datetime.combine(start_day, start_t)),
        tz.localize(datetime.datetime.combine(end_day, end_t)),
    )


@dataclass
class RequestDay:
    """One calendar day of a prospective request, for the day-by-day table."""

    day: datetime.date
    counted: Decimal  # working days this date contributes (0, 0.5, 1)
    label: str  # "Full day", "Morning", "Afternoon", "Weekend", "Not a working day"
    work: list  # names of scheduled work that day

    @property
    def skipped(self):
        return self.counted <= 0


MAX_BREAKDOWN_DAYS = 62


def request_breakdown(leave, work_slots):
    """Each calendar day of ``leave`` with what it counts for and any work
    scheduled that day, so requesters can check the count themselves."""
    tz = user_tz(leave.user)
    wh = working_hours(leave.user)
    holidays = user_holidays(leave.user)
    local_start = leave.start_date.astimezone(tz)
    local_end = leave.end_date.astimezone(tz)
    slots = [
        (s.start.astimezone(tz), s.end.astimezone(tz), str(s.phase) if s.phase_id else "Scheduled work")
        for s in work_slots
    ]
    rows = []
    day = local_start.date()
    while day <= local_end.date() and len(rows) < MAX_BREAKDOWN_DAYS:
        day_start = tz.localize(datetime.datetime.combine(day, datetime.time.min))
        day_end = tz.localize(datetime.datetime.combine(day + datetime.timedelta(days=1), datetime.time.min))
        counted = _d(leave.affected_days(start=day_start, end=day_end))
        if counted <= 0:
            if day.weekday() not in wh["days"]:
                label = "Weekend" if day.weekday() >= 5 else "Not a working day"
            elif day in holidays:
                label = f"Public holiday: {holidays[day]}"
            else:
                label = "Not a working day"
        elif counted >= 1:
            label = "Full day"
        elif counted != Decimal("0.50"):
            label = "Part day"
        elif day == local_start.date() and local_start.time() > wh["start"]:
            label = "Afternoon"
        else:
            label = "Morning"
        work = []
        if counted > 0:
            for s_start, s_end, name in slots:
                if s_start < day_end and s_end > day_start and name not in work:
                    work.append(name)
        rows.append(RequestDay(day=day, counted=counted, label=label, work=work))
        day += datetime.timedelta(days=1)
    return rows


@dataclass
class YearPart:
    """The share of a request falling in one leave year."""

    balance: LeaveBalance
    days: Decimal
    available_after: Decimal


@dataclass
class RequestAssessment:
    """What a prospective request means for the requester and their approver."""

    leave: object  # unsaved LeaveRequest
    days: Decimal
    balance: LeaveBalance  # for the leave year the request starts in
    available_after: Decimal
    year_parts: list  # YearPart per leave year the request touches
    approvers: list
    approver_is_fallback: bool
    work_clashes: list
    breakdown: list  # RequestDay per calendar day (capped at MAX_BREAKDOWN_DAYS)
    total_calendar_days: int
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
            errors.append("There are no working days in these dates (weekends and public holidays aren't counted).")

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
    counts = type_of_leave in LeaveRequestTypes.COUNT_TOWARDS_LEAVE
    # Each part of the request counts against its own leave year.
    year_parts = []
    year_start, year_end = leave_year_bounds(user, start_day)
    end_day = end.astimezone(user_tz(user)).date() if end > start else start_day
    while year_start <= end_day:
        bal = leave_balance(user, year_start=year_start)
        part = (
            _d(leave.affected_days(_local_midnight(user, year_start), _local_midnight(user, year_end + datetime.timedelta(days=1))))
            if end > start
            else Decimal("0")
        )
        available = bal.available
        if year_parts and config.LEAVE_AUTO_ROLLOVER and year_start > opening_year(user):
            # This year's carry-over assumes last year's unused days stay
            # unused; this request (and anything awaiting) uses some of them.
            prev = year_parts[-1]
            cap = carry_over_cap()
            left = max(prev.available_after, Decimal("0"))
            carried = (min(left, cap) if cap is not None else left).quantize(TWO_DP, rounding=ROUND_DOWN)
            available -= max(bal.carried_over - carried, Decimal("0"))
        year_parts.append(YearPart(balance=bal, days=part, available_after=available - part if counts else available))
        year_start, year_end = leave_year_bounds(user, year_end + datetime.timedelta(days=1))
    balance, available_after = year_parts[0].balance, year_parts[0].available_after
    if counts and not errors:
        for yp in year_parts:
            if yp.days > 0 and yp.available_after < 0:
                where = (
                    f" in the leave year from {yp.balance.year_start:%-d %b %Y}" if len(year_parts) > 1 else ""
                )
                msg = (
                    f"This needs {yp.days} day(s){where} but you only have {yp.available_after + yp.days} "
                    f"available (after requests already awaiting approval)."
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
    breakdown = request_breakdown(leave, work_clashes) if end > start else []
    work_days = sum(1 for r in breakdown if r.work)
    if work_clashes:
        if work_days == 1:
            clash = "on 1 of these days"
        elif work_days:
            clash = f"on {work_days} of these days"
        else:
            clash = "during this leave"
        warnings.append(
            f"You're scheduled to work {clash} (see Day by day). Your scheduler will need to rearrange it."
        )

    managers = user.get_active_managers()
    approvers = list(managers) if managers else list(leave.get_fallback_approvers())

    return RequestAssessment(
        leave=leave,
        days=days,
        balance=balance,
        available_after=available_after,
        year_parts=year_parts,
        approvers=approvers,
        approver_is_fallback=not managers,
        work_clashes=work_clashes,
        breakdown=breakdown,
        total_calendar_days=(
            (end.astimezone(user_tz(user)).date() - start_day).days + 1 if end > start else 0
        ),
        errors=errors,
        warnings=warnings,
    )
