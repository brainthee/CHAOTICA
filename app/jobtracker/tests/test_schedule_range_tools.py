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
