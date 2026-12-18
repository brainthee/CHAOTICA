"""Splitting bookings around time they mustn't cover.

Two scheduler tools share this:

* **Clear range** removes whole days from people's bookings.
* **Tidy up** removes the days a person doesn't work (weekends, public
  holidays) and the time they're on leave or otherwise unavailable.

Both work on one person at a time, in that person's own timezone, working
hours and working days (see :class:`WorkingCalendar`). Cutting a booking can
leave a piece before and/or after the cut. A piece's new edges are moved onto
working time: a piece that now ends at, say, Saturday midnight ends at
Friday's close of business instead, and one that now starts on Sunday starts
on Monday morning. Pieces shorter than :data:`MIN_PIECE` are dropped.

Nothing here checks permissions or records history: the views do that.
"""

from datetime import datetime, time, timedelta

from django.db import transaction

MIN_PIECE = timedelta(minutes=15)
_SEARCH_DAYS = 366


class WorkingCalendar:
    """One person's working time: their unit's hours and working weekdays,
    minus public holidays for their country (plus global ones), in their
    timezone. Built on :mod:`chaotica_utils.utils.leave`, which leave uses."""

    def __init__(self, user):
        from chaotica_utils.utils.leave import user_holidays, user_tz, working_hours

        hours = working_hours(user)
        self.start_t = hours["start"]
        self.end_t = hours["end"]
        self.weekdays = hours["days"]
        self.holidays = user_holidays(user)
        self.tz = user_tz(user)

    def local(self, dt):
        return dt.astimezone(self.tz)

    def at(self, day, t):
        """An aware datetime for ``day`` at wall-clock ``t`` in this timezone."""
        return self.tz.localize(datetime.combine(day, t))

    def midnight(self, day):
        return self.at(day, time.min)

    def is_working_day(self, day):
        return day.weekday() in self.weekdays and day not in self.holidays

    def next_working_day(self, day):
        for _ in range(_SEARCH_DAYS):
            if self.is_working_day(day):
                return day
            day += timedelta(days=1)
        return None

    def prev_working_day(self, day):
        for _ in range(_SEARCH_DAYS):
            if self.is_working_day(day):
                return day
            day -= timedelta(days=1)
        return None

    def snap_start(self, dt):
        """Move a new start forward onto working time."""
        local = self.local(dt)
        day, t = local.date(), local.time()
        if self.is_working_day(day):
            if self.start_t <= t < self.end_t:
                return dt
            if t < self.start_t:
                return self.at(day, self.start_t)
        nxt = self.next_working_day(day + timedelta(days=1))
        return self.at(nxt, self.start_t) if nxt else None

    def snap_end(self, dt):
        """Move a new end back onto working time."""
        local = self.local(dt)
        day, t = local.date(), local.time()
        if t == time.min:
            # Midnight ends the day before.
            day, t = day - timedelta(days=1), time.max
        if self.is_working_day(day):
            if self.start_t < t <= self.end_t:
                return dt
            if t > self.end_t:
                return self.at(day, self.end_t)
        prev = self.prev_working_day(day - timedelta(days=1))
        return self.at(prev, self.end_t) if prev else None

    def non_working_days(self, first, last):
        """Cut intervals for the non-working days from ``first`` to ``last``."""
        cuts = []
        day = first
        while day <= last:
            if not self.is_working_day(day):
                cuts.append((self.midnight(day), self.midnight(day + timedelta(days=1))))
            day += timedelta(days=1)
        return cuts

    def whole_days(self, first, last):
        """The interval from the start of ``first`` to the end of ``last``."""
        return self.midnight(first), self.midnight(last + timedelta(days=1))


def carve(start, end, cuts, cal, keep_off_hours=False):
    """``[(start, end), ...]`` left of ``start``-``end`` once ``cuts`` are
    removed, with new edges moved onto working time (see module docs).
    Returns ``[(start, end)]`` unchanged when no cut touches it.

    A piece with no working time in it (say the Saturday left when a booking
    running Monday to Saturday loses Monday to Friday) is dropped, unless
    ``keep_off_hours``: then it stays as it was, since it lies outside what
    was asked to be removed."""
    pieces = [(start, end, False, False)]  # (start, end, start is new, end is new)
    for cut_start, cut_end in sorted(cuts):
        out = []
        for p_start, p_end, new_s, new_e in pieces:
            if cut_end <= p_start or cut_start >= p_end:
                out.append((p_start, p_end, new_s, new_e))
                continue
            if p_start < cut_start:
                out.append((p_start, cut_start, new_s, True))
            if cut_end < p_end:
                out.append((cut_end, p_end, True, new_e))
        pieces = out
    result = []
    for raw_start, raw_end, new_s, new_e in pieces:
        p_start = cal.snap_start(raw_start) if new_s else raw_start
        p_end = cal.snap_end(raw_end) if new_e else raw_end
        if p_start is None or p_end is None or p_end - p_start < MIN_PIECE:
            if keep_off_hours and raw_end - raw_start >= MIN_PIECE:
                result.append((raw_start, raw_end))
            continue
        result.append((p_start, p_end))
    return result


def _copy_fields(obj):
    return {
        f.attname: getattr(obj, f.attname)
        for f in obj._meta.concrete_fields
        if not f.primary_key and f.name not in ("start", "end")
    }


def replace_with_pieces(obj, pieces):
    """Replace a slot or comment with ``pieces`` (copies of it with new
    times) and delete it. Returns the new objects."""
    from .models import TimeSlot

    fields = _copy_fields(obj)
    created = []
    with transaction.atomic():
        for start, end in pieces:
            piece = type(obj)(start=start, end=end, **fields)
            if isinstance(piece, TimeSlot):
                # A leftover piece of an existing booking, not a new one.
                piece.save(allow_closed_phase=True)
            else:
                piece.save()
            created.append(piece)
        obj.delete()
    return created


def plan_clear(user, first_day, last_day, items):
    """For Clear range: ``[(item, pieces), ...]`` for each slot/comment of
    ``user`` in ``items`` once the days ``first_day``-``last_day`` are
    removed (an empty ``pieces`` means it goes completely)."""
    cal = WorkingCalendar(user)
    cut = cal.whole_days(first_day, last_day)
    return [
        (item, carve(item.start, item.end, [cut], cal, keep_off_hours=True))
        for item in items
    ]


def plan_tidy(user, first_day, last_day, slots, unavailable):
    """For Tidy up: ``[(slot, pieces), ...]`` for each of ``slots`` that
    changes once ``user``'s non-working days and the ``unavailable`` slots
    (leave etc.) between ``first_day`` and ``last_day`` are removed."""
    cal = WorkingCalendar(user)
    lo, hi = cal.whole_days(first_day, last_day)
    cuts = cal.non_working_days(first_day, last_day)
    cuts += [(max(u.start, lo), min(u.end, hi)) for u in unavailable if u.start < hi and u.end > lo]
    plan = []
    for slot in slots:
        pieces = carve(slot.start, slot.end, cuts, cal)
        if pieces != [(slot.start, slot.end)]:
            plan.append((slot, pieces))
    return plan


def local_day(user, dt):
    """The calendar date of ``dt`` for ``user``."""
    return WorkingCalendar(user).local(dt).date()
