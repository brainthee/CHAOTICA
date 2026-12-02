"""Leave balance: carry-over, in-progress / cross-year leave, and the rollover."""

import datetime
from decimal import Decimal
from unittest import mock

from constance.test import override_config
from django.test import TestCase
from django.utils import timezone

from chaotica_utils.enums import LeaveRequestTypes
from chaotica_utils.models import User
from chaotica_utils.models.leave import LeaveRequest
from chaotica_utils.utils.leave import (
    leave_balance,
    leave_year_bounds,
    record_opening_year,
    user_tz,
)

# Wednesday 18 Nov 2026, midday UTC. Leave year (1 Sep renewal): 1 Sep 2026 - 31 Aug 2027.
NOW = datetime.datetime(2026, 11, 18, 12, 0, tzinfo=datetime.timezone.utc)


class _Base(TestCase):
    def setUp(self):
        User.objects.create_user(email="root@bal.com", password="pw")
        self.user = User.objects.create_user(email="person@bal.com", password="pw")
        self.user.contracted_leave = 25
        self.user.carry_over_leave = Decimal("3")
        self.user.contracted_leave_renewal = datetime.date(2023, 9, 1)
        self.user.pref_timezone = "UTC"
        self.user.save()
        patcher = mock.patch("django.utils.timezone.now", return_value=NOW)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _dt(self, day, hh, mm=0):
        return user_tz(self.user).localize(datetime.datetime.combine(day, datetime.time(hh, mm)))

    def _leave(self, start, end, **kw):
        kw.setdefault("authorised", True)
        return LeaveRequest.objects.create(
            user=self.user,
            start_date=start,
            end_date=end,
            type_of_leave=LeaveRequestTypes.ANNUAL_LEAVE,
            **kw,
        )

    def _week(self, monday, **kw):
        return self._leave(self._dt(monday, 9), self._dt(monday + datetime.timedelta(days=4), 17, 30), **kw)


class BalanceTests(_Base):
    def test_carry_over_counts_towards_remaining(self):
        bal = leave_balance(self.user)
        self.assertEqual(bal.total, Decimal("28"))
        self.assertEqual(bal.remaining, Decimal("28"))
        self.assertEqual(User.objects.get(pk=self.user.pk).remaining_leave(), Decimal("28"))

    def test_leave_in_progress_splits_into_taken_and_booked(self):
        self._week(datetime.date(2026, 11, 16))  # Mon-Fri around "now" (Wed)
        bal = leave_balance(self.user)
        # "Now" is Wed: Mon-Tue taken, Wed (today) - Fri booked.
        self.assertEqual(bal.taken, Decimal("2.00"))
        self.assertEqual(bal.booked, Decimal("3.00"))
        self.assertEqual(bal.remaining, Decimal("23.00"))

    def test_leave_across_the_renewal_only_counts_this_years_part(self):
        # Mon 30 Aug - Wed 1 Sep 2027: two days this year, one next.
        self._leave(self._dt(datetime.date(2027, 8, 30), 9), self._dt(datetime.date(2027, 9, 1), 17, 30))
        self.assertEqual(leave_balance(self.user).booked, Decimal("2.00"))

    def test_declined_ignored_and_undecided_awaiting(self):
        self._week(datetime.date(2026, 12, 7), authorised=False, declined=True)
        self._week(datetime.date(2026, 12, 14), authorised=False)
        bal = leave_balance(self.user)
        self.assertEqual(bal.booked, Decimal("0"))
        self.assertEqual(bal.awaiting, Decimal("5.00"))
        self.assertEqual(bal.remaining, Decimal("28"))
        self.assertEqual(bal.available, Decimal("23.00"))

    def test_undecided_request_in_the_past_no_longer_held(self):
        self._week(datetime.date(2026, 11, 2), authorised=False)
        self.assertEqual(leave_balance(self.user).awaiting, Decimal("0"))

    def test_29_february_renewal_does_not_crash(self):
        self.user.contracted_leave_renewal = datetime.date(2024, 2, 29)
        start, end = leave_year_bounds(self.user)
        self.assertEqual(start, datetime.date(2026, 2, 28))
        self.assertEqual(end, datetime.date(2027, 2, 27))


class CarryOverTests(_Base):
    """Hand-entered carry-over opens a year; later years carry live."""

    def _pin(self, carried, year):
        # Queryset update so the save() re-pin doesn't kick in.
        User.objects.filter(pk=self.user.pk).update(
            carry_over_leave=Decimal(carried), leave_carry_over_year=year
        )
        self.user = User.objects.get(pk=self.user.pk)

    def _last_year(self, carried="2"):
        # Last year (Sep 2025 - Aug 2026): 25 + 2 carried, 10 days taken -> 17 unused.
        self._pin(carried, datetime.date(2025, 9, 1))
        self._week(datetime.date(2026, 3, 2))
        self._week(datetime.date(2026, 3, 9))

    def _carried(self):
        return leave_balance(User.objects.get(pk=self.user.pk)).carried_over

    def test_unpinned_figure_is_pinned_to_the_current_year(self):
        User.objects.filter(pk=self.user.pk).update(leave_carry_over_year=None)
        self.user = User.objects.get(pk=self.user.pk)
        self.assertEqual(leave_balance(self.user).carried_over, Decimal("3"))
        self.assertEqual(record_opening_year(self.user), datetime.date(2026, 9, 1))
        self.assertIsNone(record_opening_year(self.user))
        self.assertEqual(self._carried(), Decimal("3"))

    @override_config(LEAVE_CARRY_OVER_MAX=5)
    def test_unused_leave_carries_capped(self):
        self._last_year()
        self.assertEqual(self._carried(), Decimal("5"))
        self.assertEqual(User.objects.get(pk=self.user.pk).remaining_leave(), Decimal("30"))

    @override_config(LEAVE_CARRY_OVER_MAX=-1)
    def test_no_cap(self):
        self._last_year()
        self.assertEqual(self._carried(), Decimal("17.00"))

    @override_config(LEAVE_CARRY_OVER_MAX=0)
    def test_zero_cap_means_no_carry_over(self):
        self._last_year()
        self.assertEqual(self._carried(), Decimal("0"))

    @override_config(LEAVE_CARRY_OVER_MAX=-1)
    def test_late_change_to_last_years_leave_flows_through(self):
        self._last_year()
        LeaveRequest.objects.filter(user=self.user).order_by("start_date").first().cancel()
        self.assertEqual(self._carried(), Decimal("22.00"))

    @override_config(LEAVE_CARRY_OVER_MAX=-1)
    def test_chains_across_years(self):
        # Opening 0 in Sep 2024; 2024-25 unused 25; 2025-26 has 50, 10 taken -> 40.
        self._pin("0", datetime.date(2024, 9, 1))
        self._week(datetime.date(2026, 3, 2))
        self._week(datetime.date(2026, 3, 9))
        self.assertEqual(self._carried(), Decimal("40.00"))

    def test_years_before_the_opening_year_carry_nothing(self):
        self.assertEqual(
            leave_balance(self.user, year_start=datetime.date(2025, 9, 1)).carried_over, Decimal("0")
        )

    def test_editing_carry_over_repins_to_current_year(self):
        self._pin("2", datetime.date(2024, 9, 1))
        self.user.carry_over_leave = Decimal("4")
        self.user.save()
        self.assertEqual(User.objects.get(pk=self.user.pk).leave_carry_over_year, datetime.date(2026, 9, 1))

    @override_config(LEAVE_CARRY_OVER_MAX=-1)
    def test_moving_renewal_keeps_the_figure_on_its_period(self):
        # 5 days opened Sep 2024; moving renewal to 1 Jan must not bring the
        # old 5 back as this year's carry-over.
        self._pin("5", datetime.date(2024, 9, 1))
        self.user.contracted_leave_renewal = datetime.date(2023, 1, 1)
        self.user.save()
        user = User.objects.get(pk=self.user.pk)
        self.assertEqual(user.leave_carry_over_year, datetime.date(2024, 9, 1))
        # Opening year is now 2024 (Jan-Dec); 2025 carried the unused 30 of
        # 2024, 2026 the unused 55 of 2025: nothing to do with the old 5.
        self.assertEqual(leave_balance(user).carried_over, Decimal("55.00"))

    def test_csv_style_string_values_save(self):
        user = User.objects.get(pk=self.user.pk)
        user.contracted_leave_renewal = "2024-09-01"
        user.carry_over_leave = "3"
        user.save()  # must not crash, and "3" == 3.00 is no change
        user = User.objects.get(pk=self.user.pk)
        self.assertEqual(user.contracted_leave_renewal, datetime.date(2024, 9, 1))
        self.assertEqual(user.carry_over_leave, Decimal("3"))

    def test_unrelated_save_does_not_repin(self):
        self._pin("2", datetime.date(2025, 9, 1))
        self.user.first_name = "Renamed"
        self.user.save()
        self.assertEqual(User.objects.get(pk=self.user.pk).leave_carry_over_year, datetime.date(2025, 9, 1))

    @override_config(LEAVE_AUTO_ROLLOVER=False)
    def test_manual_mode_always_counts_the_figure(self):
        self._pin("3", datetime.date(2020, 9, 1))
        self.assertEqual(leave_balance(self.user).carried_over, Decimal("3"))


class RequestFormTests(_Base):
    class _Req:
        def __init__(self, user):
            self.user = user

    def _form(self, **data):
        from chaotica_utils.forms.common import LeaveRequestForm

        base = dict(start_day="2026-12-07", start_part="full", end_day="2026-12-11",
                    end_part="full", type_of_leave=LeaveRequestTypes.ANNUAL_LEAVE, notes="")
        base.update(data)
        return LeaveRequestForm(base, request=self._Req(self.user))

    def test_half_days_count_as_half(self):
        form = self._form(start_part="pm", end_part="am")
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.assessment.days, Decimal("4.00"))
        self.assertEqual(form.instance.display_range(), "Mon 7 Dec (afternoon) – Fri 11 Dec 2026 (morning)")

    def test_single_morning(self):
        form = self._form(end_day="2026-12-07", end_part="am")
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.assessment.days, Decimal("0.50"))
        self.assertEqual(form.instance.display_range(), "Mon 7 Dec 2026 (morning)")

    def test_single_morning_from_first_day_choice(self):
        form = self._form(end_day="2026-12-07", start_part="am")
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.assessment.days, Decimal("0.50"))
        self.assertEqual(form.instance.display_range(), "Mon 7 Dec 2026 (morning)")

    def test_single_afternoon(self):
        form = self._form(end_day="2026-12-07", start_part="pm")
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.instance.display_range(), "Mon 7 Dec 2026 (afternoon)")

    def test_morning_only_first_day_rejected_over_several_days(self):
        form = self._form(start_part="am")
        self.assertFalse(form.is_valid())
        self.assertIn("start_part", form.errors)

    def test_breakdown_lists_each_day_and_skips_weekends(self):
        form = self._form(start_day="2026-12-04", start_part="pm", end_day="2026-12-08", end_part="am")
        self.assertTrue(form.is_valid(), form.errors)
        rows = [(r.day.isoformat(), r.label, r.counted) for r in form.assessment.breakdown]
        self.assertEqual(rows, [
            ("2026-12-04", "Afternoon", Decimal("0.50")),
            ("2026-12-05", "Weekend", Decimal("0.00")),
            ("2026-12-06", "Weekend", Decimal("0.00")),
            ("2026-12-07", "Full day", Decimal("1.00")),
            ("2026-12-08", "Morning", Decimal("0.50")),
        ])
        self.assertEqual(form.assessment.days, Decimal("2.00"))

    def test_overlap_blocks_but_declined_does_not(self):
        self._week(datetime.date(2026, 12, 7), authorised=False, declined=True)
        self.assertTrue(self._form().is_valid())
        self._week(datetime.date(2026, 12, 7), authorised=False)
        self.assertFalse(self._form().is_valid())

    @override_config(LEAVE_ENFORCE_LIMIT=False)
    def test_over_balance_needs_acknowledging(self):
        self.user.contracted_leave = 2
        self.user.carry_over_leave = 0
        self.user.save()
        form = self._form()
        self.assertFalse(form.is_valid())
        self.assertIn("acknowledge", form.errors)
        self.assertTrue(self._form(acknowledge="on").is_valid())

    @override_config(LEAVE_ENFORCE_LIMIT=True)
    def test_over_balance_blocked_when_enforced(self):
        self.user.contracted_leave = 2
        self.user.carry_over_leave = 0
        self.user.save()
        self.assertFalse(self._form(acknowledge="on").is_valid())

    def test_weekend_only_is_rejected(self):
        self.assertFalse(self._form(start_day="2026-12-12", end_day="2026-12-13").is_valid())


class PublicHolidayTests(_Base):
    """Recorded holidays for the user's country (and global ones) aren't leave."""

    def setUp(self):
        super().setUp()
        from chaotica_utils.models import Holiday

        self.user.country = "GB"
        self.user.save()
        Holiday.objects.create(date=datetime.date(2026, 12, 25), country="GB", reason="Christmas Day")
        Holiday.objects.create(date=datetime.date(2026, 12, 28), country="GB", reason="Boxing Day (observed)")
        Holiday.objects.create(date=datetime.date(2026, 12, 24), country="DE", reason="Heiligabend")
        self.user = User.objects.get(pk=self.user.pk)  # drop instance caches

    def _form(self, **data):
        from chaotica_utils.forms.common import LeaveRequestForm

        base = dict(start_day="2026-12-21", start_part="full", end_day="2027-01-01",
                    end_part="full", type_of_leave=LeaveRequestTypes.ANNUAL_LEAVE, notes="",
                    acknowledge="on")
        base.update(data)
        return LeaveRequestForm(base, request=RequestFormTests._Req(self.user))

    def test_christmas_fortnight_skips_country_holidays_only(self):
        form = self._form()
        self.assertTrue(form.is_valid(), form.errors)
        # 10 weekdays, less 25th and 28th (GB); the German 24th still counts.
        self.assertEqual(form.assessment.days, Decimal("8.00"))
        labels = {r.day: r.label for r in form.assessment.breakdown}
        self.assertEqual(labels[datetime.date(2026, 12, 25)], "Public holiday: Christmas Day")
        self.assertEqual(labels[datetime.date(2026, 12, 24)], "Full day")

    def test_half_days_next_to_holidays(self):
        form = self._form(start_day="2026-12-24", start_part="pm", end_day="2026-12-29", end_part="am")
        self.assertTrue(form.is_valid(), form.errors)
        # 24th pm (0.5) + 25th hol + weekend + 28th hol + 29th am (0.5)
        self.assertEqual(form.assessment.days, Decimal("1.00"))

    def test_holiday_only_request_rejected(self):
        form = self._form(start_day="2026-12-25", end_day="2026-12-25")
        self.assertFalse(form.is_valid())

    def test_global_holiday_applies_to_everyone(self):
        from chaotica_utils.models import Holiday

        Holiday.objects.create(date=datetime.date(2026, 12, 29), country=None, reason="Company closure")
        form = self._form()
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.assessment.days, Decimal("7.00"))

    def test_existing_leave_recounted(self):
        leave = self._leave(self._dt(datetime.date(2026, 12, 21), 9), self._dt(datetime.date(2026, 12, 25), 17, 30))
        self.assertEqual(leave.affected_days(), 4)


class RequestRangeLimitTests(_Base):
    _Req = RequestFormTests._Req
    _form = RequestFormTests._form

    def test_more_than_a_year_rejected(self):
        self.assertIn("end_day", self._form(start_day="2026-12-07", end_day="2027-12-31").errors)

    def test_far_future_or_past_rejected(self):
        self.assertIn("start_day", self._form(start_day="2260-01-01", end_day="2260-01-02").errors)
        self.assertIn("start_day", self._form(start_day="1700-01-01", end_day="1700-01-02").errors)


class CrossYearRequestTests(_Base):
    _Req = RequestFormTests._Req
    _form = RequestFormTests._form

    @override_config(LEAVE_ENFORCE_LIMIT=True)
    def test_each_part_checked_against_its_own_year(self):
        # Renewal 1 Sep: Mon 30 Aug - Thu 2 Sep 2027 = 2 days this year, 2 next.
        User.objects.filter(pk=self.user.pk).update(contracted_leave=2, carry_over_leave=0)
        self.user = User.objects.get(pk=self.user.pk)
        form = self._form(start_day="2027-08-30", end_day="2027-09-02")
        self.assertTrue(form.is_valid(), form.errors)
        parts = form.assessment.year_parts
        self.assertEqual([(p.balance.year_start, p.days) for p in parts], [
            (datetime.date(2026, 9, 1), Decimal("2.00")),
            (datetime.date(2027, 9, 1), Decimal("2.00")),
        ])
        self.assertEqual(parts[0].available_after, Decimal("0.00"))

    @override_config(LEAVE_ENFORCE_LIMIT=True)
    def test_short_next_year_blocks(self):
        User.objects.filter(pk=self.user.pk).update(contracted_leave=2, carry_over_leave=0)
        self.user = User.objects.get(pk=self.user.pk)
        form = self._form(start_day="2027-08-30", end_day="2027-09-08")
        self.assertFalse(form.is_valid())
        self.assertIn("leave year from 1 Sep 2027", " ".join(form.non_field_errors()))


class NoTimezoneSourceTests(TestCase):
    def test_user_without_unit_or_timezone_pref(self):
        User.objects.create_user(email="root@notz.com", password="pw")
        user = User.objects.create_user(email="notz@notz.com", password="pw")
        User.objects.filter(pk=user.pk).update(pref_timezone=None)
        user = User.objects.get(pk=user.pk)
        self.assertTrue(hasattr(user_tz(user), "localize"))
        self.assertIsNotNone(leave_balance(user).remaining)


class UnitWorkingDaysTests(_Base):
    def _unit(self, days, start=datetime.time(9), end=datetime.time(17, 30)):
        from jobtracker.models import OrganisationalUnit, OrganisationalUnitMember

        unit = OrganisationalUnit.objects.create(
            name="Sun-Thu", businessHours_days=days, businessHours_startTime=start,
            businessHours_endTime=end, businessHours_timezone="UTC",
        )
        OrganisationalUnitMember.objects.create(unit=unit, member=self.user)
        self.user = User.objects.get(pk=self.user.pk)

    def test_sun_to_thu_unit(self):
        self._unit([0, 1, 2, 3, 4])  # Sunday as 0
        # Sun 6 - Sat 12 Dec 2026: Sun-Thu count, Fri/Sat don't.
        leave = self._leave(self._dt(datetime.date(2026, 12, 6), 9), self._dt(datetime.date(2026, 12, 12), 17, 30))
        self.assertEqual(leave.affected_days(), 5)
        from chaotica_utils.utils.leave import request_breakdown

        labels = {r.day.weekday(): r.label for r in request_breakdown(leave, [])}
        self.assertEqual(labels[4], "Not a working day")  # Friday
        self.assertEqual(labels[6], "Full day")  # Sunday

    def test_sunday_as_seven_also_understood(self):
        self._unit([7, 1, 2, 3, 4])
        leave = self._leave(self._dt(datetime.date(2026, 12, 6), 9), self._dt(datetime.date(2026, 12, 6), 17, 30))
        self.assertEqual(leave.affected_days(), 1)

    def test_overnight_hours_never_go_negative(self):
        self._unit([1, 2, 3, 4, 5], start=datetime.time(22), end=datetime.time(6))
        leave = self._week(datetime.date(2026, 12, 7))
        self.assertEqual(leave.affected_days(), 5)


class LegacyShapeTests(_Base):
    def test_leave_ending_at_midnight_is_not_a_morning(self):
        leave = self._leave(self._dt(datetime.date(2026, 12, 7), 0), self._dt(datetime.date(2026, 12, 9), 0))
        self.assertEqual(leave.display_range(), "Mon 7 Dec – Tue 8 Dec 2026")

    def test_odd_part_day_is_not_called_morning(self):
        from chaotica_utils.utils.leave import request_breakdown

        leave = self._leave(self._dt(datetime.date(2026, 12, 7), 10), self._dt(datetime.date(2026, 12, 7), 17, 30))
        self.assertEqual(request_breakdown(leave, [])[0].label, "Part day")

    def test_taken_plus_booked_equals_days(self):
        leave = self._leave(self._dt(datetime.date(2026, 11, 17), 10), self._dt(datetime.date(2026, 11, 19), 16))
        bal = leave_balance(self.user)
        self.assertEqual(bal.taken + bal.booked, Decimal(str(leave.days)).quantize(Decimal("0.01")))


class CrossYearCarryTests(_Base):
    _Req = RequestFormTests._Req
    _form = RequestFormTests._form

    @override_config(LEAVE_ENFORCE_LIMIT=True, LEAVE_CARRY_OVER_MAX=5)
    def test_next_year_carry_assumes_this_years_part_is_used(self):
        # 5 a year. Using all 5 of this year's leaves nothing to carry, so
        # next year has 5, not the 10 it would have if the 5 stayed unused.
        User.objects.filter(pk=self.user.pk).update(contracted_leave=5, carry_over_leave=0)
        self.user = User.objects.get(pk=self.user.pk)
        # Wed 25 - Tue 31 Aug (this year, 5) + Wed 1 - Wed 8 Sep (next, 6)
        form = self._form(start_day="2027-08-25", end_day="2027-09-08")
        self.assertFalse(form.is_valid())
        self.assertIn("leave year from 1 Sep 2027", " ".join(form.non_field_errors()))


class HolidayParityTests(_Base):
    def test_list_pages_and_single_pages_agree_on_blank_country_holidays(self):
        from chaotica_utils.models import Holiday
        from chaotica_utils.utils.leave import prime_holidays, user_holidays

        Holiday.objects.create(date=datetime.date(2026, 12, 29), country="", reason="Closure")
        primed = User.objects.get(pk=self.user.pk)
        prime_holidays([primed])
        fresh = User.objects.get(pk=self.user.pk)
        self.assertIn(datetime.date(2026, 12, 29), primed._leave_holidays_cache)
        self.assertEqual(primed._leave_holidays_cache, user_holidays(fresh))
