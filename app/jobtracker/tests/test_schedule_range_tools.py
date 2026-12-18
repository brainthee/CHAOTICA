"""Clear range (and the splitting engine it shares with Tidy up)."""

import datetime as dt
from urllib.parse import urlencode

import pytz
from django.urls import reverse

from chaotica_utils.models import Holiday
from jobtracker import schedule_history
from jobtracker.enums import DefaultTimeSlotTypes, JobStatuses, PhaseStatuses, TimeSlotDeliveryRole
from jobtracker.models import ScheduleAction, TimeSlot, TimeSlotType

from .test_job_phase_cascades import CascadeTestBase

LONDON = pytz.timezone("Europe/London")
SYDNEY = pytz.timezone("Australia/Sydney")
# Mon 1 Mar 2027 (no clock change nearby in either zone).
MON = dt.date(2027, 3, 1)


def day(n):
    return MON + dt.timedelta(days=n)


class RangeToolBase(CascadeTestBase):
    tz = LONDON

    def setUp(self):
        super().setUp()
        self.actor.pref_timezone = self.tz.zone
        self.actor.save()
        self._set_job_status(JobStatuses.SCOPING_COMPLETE)
        self.phase = self._phase(PhaseStatuses.SCHEDULED_CONFIRMED)
        self.http.force_login(self.actor)

    def at(self, d, h, m=0):
        return self.tz.localize(dt.datetime.combine(d, dt.time(h, m)))

    def book(self, first, last, slot_type=None, phase="default"):
        return TimeSlot.objects.create(
            user=self.actor,
            slot_type=slot_type or self.delivery_type,
            phase=self.phase if phase == "default" else phase,
            deliveryRole=TimeSlotDeliveryRole.DELIVERY,
            start=self.at(first, 9),
            end=self.at(last, 17, 30),
        )

    def times(self, qs=None):
        qs = qs if qs is not None else TimeSlot.objects.filter(user=self.actor)
        return [
            (s.start.astimezone(self.tz).strftime("%a %d %H:%M"), s.end.astimezone(self.tz).strftime("%a %d %H:%M"))
            for s in sorted(qs, key=lambda s: s.start)
        ]


class ClearRangeTests(RangeToolBase):
    def clear(self, first, last, **extra):
        params = {
            "start": self.at(first, 9).isoformat(),
            "end": self.at(last, 17, 30).isoformat(),
            "resource_id": self.actor.pk,
            **extra,
        }
        url = reverse("clear_scheduler_range") + "?" + urlencode(params)
        return self.http.post(url, {"user_action": "approve_action"}).json()

    def test_clearing_a_middle_day_trims_both_sides(self):
        self.book(day(0), day(4))
        self.assertTrue(self.clear(day(2), day(2))["form_is_valid"])
        self.assertEqual(
            self.times(),
            [("Mon 01 09:00", "Tue 02 17:30"), ("Thu 04 09:00", "Fri 05 17:30")],
        )

    def test_pieces_skip_the_weekend(self):
        # Wed 3 - Wed 10; clear Fri 5 - Mon 8.
        self.book(day(2), day(9))
        self.clear(day(4), day(7))
        self.assertEqual(
            self.times(),
            [("Wed 03 09:00", "Thu 04 17:30"), ("Tue 09 09:00", "Wed 10 17:30")],
        )

    def test_pieces_skip_holidays(self):
        Holiday.objects.create(date=day(3), country=None, reason="Bank hol")
        self.book(day(0), day(4))
        self.clear(day(1), day(2))  # Tue-Wed; Thu is a holiday
        self.assertEqual(self.times(), [("Mon 01 09:00", "Mon 01 17:30"), ("Fri 05 09:00", "Fri 05 17:30")])

    def test_leave_is_kept(self):
        leave_type = TimeSlotType.get_builtin_object(DefaultTimeSlotTypes.LEAVE)
        leave = self.book(day(2), day(2), slot_type=leave_type, phase=None)
        self.book(day(0), day(4))
        self.clear(day(0), day(4))
        self.assertTrue(TimeSlot.objects.filter(pk=leave.pk).exists())
        self.assertEqual(TimeSlot.objects.filter(user=self.actor).count(), 1)

    def test_undo_restores_exactly(self):
        self.book(day(0), day(4))
        before = self.times()
        self.clear(day(2), day(2))
        action = ScheduleAction.objects.latest("pk")
        schedule_history.revert(action, self.actor)
        self.assertEqual(self.times(), before)
        self.assertEqual(TimeSlot.objects.filter(user=self.actor).count(), 1)

    def test_scoped_clear_trims_instead_of_deleting(self):
        self.book(day(0), day(4))
        self.clear(day(2), day(2), phase=self.phase.pk)
        self.assertEqual(len(self.times()), 2)

    def test_finished_phase_bookings_kept(self):
        done = self._phase(PhaseStatuses.DELIVERED)
        self.book(day(0), day(4), phase=done)
        data = self.clear(day(2), day(2))
        self.assertTrue(data["form_is_valid"])
        self.assertEqual(self.times(), [("Mon 01 09:00", "Fri 05 17:30")])

    def test_preview_lists_pieces(self):
        self.book(day(0), day(4))
        params = {
            "start": self.at(day(2), 9).isoformat(),
            "end": self.at(day(2), 17, 30).isoformat(),
            "resource_id": self.actor.pk,
        }
        html = self.http.get(reverse("clear_scheduler_range") + "?" + urlencode(params)).json()["html_form"]
        self.assertIn("Tue 2 Mar", html)
        self.assertIn("Thu 4 Mar", html)
        self.assertEqual(TimeSlot.objects.filter(user=self.actor).count(), 1)


class ClearRangeOtherTimezoneTests(RangeToolBase):
    tz = SYDNEY

    def test_days_are_the_persons_own(self):
        self.book(day(0), day(4))
        params = {
            "start": self.at(day(2), 9).isoformat(),
            "end": self.at(day(2), 17, 30).isoformat(),
            "resource_id": self.actor.pk,
        }
        url = reverse("clear_scheduler_range") + "?" + urlencode(params)
        self.http.post(url, {"user_action": "approve_action"})
        self.assertEqual(
            self.times(),
            [("Mon 01 09:00", "Tue 02 17:30"), ("Thu 04 09:00", "Fri 05 17:30")],
        )


class LeaveDeleteTests(RangeToolBase):
    def test_leave_slot_cannot_be_deleted_from_scheduler(self):
        leave_type = TimeSlotType.get_builtin_object(DefaultTimeSlotTypes.LEAVE)
        leave = self.book(day(2), day(2), slot_type=leave_type, phase=None)
        url = reverse("delete_scheduler_slot", kwargs={"pk": leave.pk})
        data = self.http.post(url, HTTP_X_REQUESTED_WITH="XMLHttpRequest").json()
        self.assertFalse(data["form_is_valid"])
        self.assertTrue(TimeSlot.objects.filter(pk=leave.pk).exists())


class TidyRangeTests(RangeToolBase):
    def tidy(self, first, last, post=True, **extra):
        params = {
            "start": self.at(first, 9).isoformat(),
            "end": self.at(last, 17, 30).isoformat(),
            "resource_id": self.actor.pk,
            **extra,
        }
        url = reverse("tidy_scheduler_range") + "?" + urlencode(params)
        if post:
            return self.http.post(url, {"user_action": "approve_action"}).json()
        return self.http.get(url).json()

    def test_splits_around_weekend(self):
        # Mon 1 - Fri 12 runs over the weekend of 6-7 Mar.
        self.book(day(0), day(11))
        self.assertTrue(self.tidy(day(0), day(11))["form_is_valid"])
        self.assertEqual(
            self.times(),
            [("Mon 01 09:00", "Fri 05 17:30"), ("Mon 08 09:00", "Fri 12 17:30")],
        )

    def test_splits_around_full_day_leave_and_keeps_leave(self):
        leave_type = TimeSlotType.get_builtin_object(DefaultTimeSlotTypes.LEAVE)
        leave = self.book(day(2), day(2), slot_type=leave_type, phase=None)
        self.book(day(0), day(4))
        self.tidy(day(0), day(4))
        work = TimeSlot.objects.filter(user=self.actor).exclude(pk=leave.pk)
        self.assertEqual(
            self.times(work),
            [("Mon 01 09:00", "Tue 02 17:30"), ("Thu 04 09:00", "Fri 05 17:30")],
        )
        self.assertTrue(TimeSlot.objects.filter(pk=leave.pk).exists())

    def test_half_day_leave_trims_to_the_other_half(self):
        leave_type = TimeSlotType.get_builtin_object(DefaultTimeSlotTypes.LEAVE)
        TimeSlot.objects.create(
            user=self.actor, slot_type=leave_type,
            start=self.at(day(2), 9), end=self.at(day(2), 13),
        )
        self.book(day(0), day(4))
        self.tidy(day(0), day(4))
        work = TimeSlot.objects.filter(user=self.actor, slot_type=self.delivery_type)
        self.assertEqual(
            self.times(work),
            [("Mon 01 09:00", "Tue 02 17:30"), ("Wed 03 13:00", "Fri 05 17:30")],
        )

    def test_holiday_removed(self):
        Holiday.objects.create(date=day(0), country=None, reason="Bank hol")
        self.book(day(0), day(4))
        self.tidy(day(0), day(4))
        self.assertEqual(self.times(), [("Tue 02 09:00", "Fri 05 17:30")])

    def test_clean_bookings_untouched_and_preview_says_so(self):
        slot = self.book(day(0), day(4))
        data = self.tidy(day(0), day(4), post=False)
        self.assertIn("Nothing to tidy", data["html_form"])
        self.tidy(day(0), day(4))
        self.assertTrue(TimeSlot.objects.filter(pk=slot.pk).exists())

    def test_only_inside_the_range(self):
        # Two weekends; tidy only the first week (Mon 1 - Sun 7).
        self.book(day(0), day(18))
        self.tidy(day(0), day(6))
        self.assertEqual(
            self.times(),
            [("Mon 01 09:00", "Fri 05 17:30"), ("Mon 08 09:00", "Fri 19 17:30")],
        )

    def test_undo(self):
        self.book(day(0), day(11))
        before = self.times()
        self.tidy(day(0), day(11))
        schedule_history.revert(ScheduleAction.objects.latest("pk"), self.actor)
        self.assertEqual(self.times(), before)

    def test_preview_changes_nothing(self):
        slot = self.book(day(0), day(11))
        html = self.tidy(day(0), day(11), post=False)["html_form"]
        self.assertIn("Fri 5 Mar 17:30", html)
        self.assertEqual(list(TimeSlot.objects.filter(user=self.actor)), [slot])


class ClearRangeClickedDaysTests(RangeToolBase):
    """The timeline sends the days clicked; a person far ahead of the viewer
    mustn't lose the next day as well."""

    tz = pytz.timezone("Asia/Singapore")

    def test_clicked_days_win_over_instants(self):
        weekday = self.book(day(0), day(4))
        saturday = self.book(day(5), day(5))
        # Mon 09:00 - Fri 17:30 in London is Mon 17:00 - Sat 01:30 here.
        params = {
            "start": LONDON.localize(dt.datetime.combine(day(0), dt.time(9))).isoformat(),
            "end": LONDON.localize(dt.datetime.combine(day(4), dt.time(17, 30))).isoformat(),
            "first_day": day(0).isoformat(),
            "last_day": day(4).isoformat(),
            "resource_id": self.actor.pk,
        }
        url = reverse("clear_scheduler_range") + "?" + urlencode(params)
        self.http.post(url, {"user_action": "approve_action"})
        self.assertFalse(TimeSlot.objects.filter(pk=weekday.pk).exists())
        self.assertTrue(TimeSlot.objects.filter(pk=saturday.pk).exists())


class ClearRangeApplyTests(RangeToolBase):
    def _request(self):
        from django.contrib.messages.storage.fallback import FallbackStorage
        from django.test import RequestFactory

        request = RequestFactory().post("/")
        request.user = self.actor
        request.session = self.http.session
        request._messages = FallbackStorage(request)
        return request

    def test_weekend_leftover_outside_range_is_kept(self):
        TimeSlot.objects.create(
            user=self.actor, slot_type=self.delivery_type, phase=self.phase,
            deliveryRole=TimeSlotDeliveryRole.DELIVERY,
            start=self.at(day(0), 9), end=self.at(day(5), 13),
        )
        ClearRangeTests.clear(self, day(0), day(4))
        self.assertEqual(self.times(), [("Sat 06 00:00", "Sat 06 13:00")])

    def test_stale_plan_items_are_skipped(self):
        from jobtracker import schedule_tidy
        from jobtracker.views.scheduler import _apply_plan
        from jobtracker.models import ScheduleActionType

        slot = self.book(day(0), day(4))
        plan = schedule_tidy.plan_clear(self.actor, day(2), day(2), [slot])
        # A second submit (or someone else) got there first.
        TimeSlot.objects.filter(pk=slot.pk).update(end=self.at(day(1), 17, 30))
        actions = ScheduleAction.objects.count()
        self.assertEqual(_apply_plan(self._request(), plan, ScheduleActionType.CLEAR), 0)
        self.assertEqual(TimeSlot.objects.filter(user=self.actor).count(), 1)
        self.assertEqual(ScheduleAction.objects.count(), actions)

    def test_bulk_clear_refreshes_each_phase_once(self):
        from unittest import mock
        from jobtracker.models import Phase

        for n in range(5):
            self.book(day(n), day(n))
        with mock.patch.object(Phase, "refresh_stored_dates", autospec=True,
                               side_effect=Phase.refresh_stored_dates) as refresh, \
                mock.patch.object(Phase, "save", autospec=True, side_effect=Phase.save) as save:
            ClearRangeTests.clear(self, day(0), day(4))
        self.assertEqual(refresh.call_count, 1)
        # Only the move back to Pending Scheduling saves the phase.
        self.assertLessEqual(save.call_count, 1)
        self.phase.refresh_from_db()
        self.assertIsNone(self.phase._start_date)


class LeaveSlotFormTests(RangeToolBase):
    def test_leave_slot_form_has_no_delete(self):
        from jobtracker.forms import NonDeliveryTimeSlotModalForm

        leave_type = TimeSlotType.get_builtin_object(DefaultTimeSlotTypes.LEAVE)
        leave = self.book(day(2), day(2), slot_type=leave_type, phase=None)
        from django.urls import reverse as rev

        internal_type = TimeSlotType.get_builtin_object(DefaultTimeSlotTypes.TRAINING)
        internal = self.book(day(3), day(3), slot_type=internal_type, phase=None)
        url = lambda s: rev("delete_scheduler_slot", kwargs={"pk": s.pk})
        from crispy_forms.utils import render_crispy_form

        html = lambda s: render_crispy_form(NonDeliveryTimeSlotModalForm(instance=s))
        self.assertIn(url(internal), html(internal))
        self.assertNotIn(url(leave), html(leave))
