"""Phase 5 of docs/planning/unit_silos.md: with UNIT_SILOS_ENABLED on, work in
another silo shows as Busy on every schedule surface (and with it off,
nothing changes).

Cast: Alpha (open) and Bravo (in the siloed category "Incident Response").
borrowed is an Alpha member booked on Bravo's job, so Alpha's scheduler can
see borrowed's schedule - but, with silos on, not what that booking is."""

import io
import json
from datetime import timedelta

from constance.test import override_config
from django.contrib.auth.models import Permission
from django.urls import reverse

from chaotica_utils.models import User
from jobtracker import schedule_history
from jobtracker.models import ScheduleActionType, TimeSlotComment, UnitCategory
from jobtracker.utils import SlotDetailVisibility, label_slots_for

from .test_access_matrix import B_PHASE, AccessMatrixBase

ON = override_config(UNIT_SILOS_ENABLED=True)
OFF = override_config(UNIT_SILOS_ENABLED=False)


class RedactionBase(AccessMatrixBase):
    def setUp(self):
        super().setUp()
        self.ir = UnitCategory.objects.create(name="Incident Response", is_siloed=True)
        self.bravo.category = self.ir
        self.bravo.save()

    def schedule(self, user):
        return self.http(user).get("/api/v1/schedule/", self.window())

    def slot_row(self, payload, slot):
        return next(r for r in payload["timeslots"] if r["id"] == slot.pk)


class ScheduleWindowTests(RedactionBase):
    def test_flag_off_changes_nothing(self):
        with OFF:
            data = self.schedule(self.a_scheduler).json()
            self.assertFalse(self.slot_row(data, self.borrowed_slot)["redacted"])
            self.assertIn(str(self.phase_b.pk), data["refs"]["phases"])

    def test_another_silos_work_is_busy(self):
        with ON:
            data = self.schedule(self.a_scheduler).json()
            row = self.slot_row(data, self.borrowed_slot)
            self.assertTrue(row["redacted"])
            self.assertEqual(row["display"]["title"], "Busy")
            self.assertIsNone(row["phase"])
            self.assertNotIn(B_PHASE, json.dumps(data))
            self.assertFalse(self.slot_row(data, self.a_slot)["redacted"])

    def test_own_booking_and_job_gate_still_show(self):
        with ON:
            data = self.schedule(self.borrowed).json()
            self.assertFalse(self.slot_row(data, self.borrowed_slot)["redacted"])
            # Bravo's people can open job B: their view of borrowed's booking.
            vis = SlotDetailVisibility(User.objects.get(pk=self.b_consultant.pk))
            self.assertTrue(vis.sees(self.borrowed_slot))

    def test_all_silos_and_superusers_see_it(self):
        self.a_scheduler.user_permissions.add(Permission.objects.get(codename="view_all_silos"))
        with ON:
            data = self.schedule(User.objects.get(pk=self.a_scheduler.pk)).json()
            self.assertFalse(self.slot_row(data, self.borrowed_slot)["redacted"])
            data = self.schedule(User.objects.get(pk=self.root.pk)).json()
            self.assertFalse(self.slot_row(data, self.borrowed_slot)["redacted"])

    def test_restricted_client_needs_the_job_gate(self):
        self.client_obj.is_restricted = True
        self.client_obj.save()
        self.a_scheduler.user_permissions.add(Permission.objects.get(codename="view_all_silos"))
        with ON:
            data = self.schedule(User.objects.get(pk=self.a_scheduler.pk)).json()
            self.assertTrue(self.slot_row(data, self.borrowed_slot)["redacted"])


class OtherSurfaceTests(RedactionBase):
    def test_clash_warnings(self):
        with ON:
            labelled = label_slots_for(User.objects.get(pk=self.a_scheduler.pk), [self.borrowed_slot])
            self.assertEqual(labelled[0].viewer_label, "Busy")
        with OFF:
            labelled = label_slots_for(User.objects.get(pk=self.a_scheduler.pk), [self.borrowed_slot])
            self.assertNotEqual(labelled[0].viewer_label, "Busy")

    def test_raw_timeslots_api(self):
        with ON:
            data = self.http(self.a_scheduler).get("/api/v1/timeslots/").json()
            row = next(r for r in data["results"] if r["id"] == self.borrowed_slot.pk)
            self.assertTrue(row["redacted"])
            self.assertIsNone(row["phase"])
            self.assertNotIn(B_PHASE, json.dumps(data))

    def test_profile_schedule_feed(self):
        url = reverse("user_schedule_timeslots", kwargs={"email": self.borrowed.email})
        with ON:
            body = self.http(self.a_scheduler).get(url, self.window()).content.decode()
            self.assertNotIn(B_PHASE, body)
            self.assertIn("Busy", body)

    def test_history(self):
        before = [schedule_history.snapshot(self.borrowed_slot)]
        self.borrowed_slot.end = self.borrowed_slot.end - timedelta(hours=1)
        self.borrowed_slot.save()
        after = [schedule_history.snapshot(self.borrowed_slot)]
        schedule_history.record(self.root, ScheduleActionType.UPDATE, before, after)
        with ON:
            rows = self.http(self.a_scheduler).get("/api/v1/schedule/actions/").json()
            rows = rows if isinstance(rows, list) else rows["results"]
            self.assertNotIn(B_PHASE, json.dumps(rows))
            self.assertTrue(all(r["job"] is None for r in rows))
        with OFF:
            rows = self.http(self.a_scheduler).get("/api/v1/schedule/actions/").json()
            rows = rows if isinstance(rows, list) else rows["results"]
            self.assertEqual(rows[0]["job"], self.job_b.pk)

    def test_live_updates(self):
        before = []
        after = [schedule_history.snapshot(self.borrowed_slot)]
        action = schedule_history.record(self.root, ScheduleActionType.CREATE, before, after)
        delta = schedule_history.build_delta(action)
        with ON:
            vis = SlotDetailVisibility(User.objects.get(pk=self.a_scheduler.pk))
            out = schedule_history.filter_delta_for_viewer(delta, vis, people_only=True)
            self.assertEqual(len(out["upserts"]), 1)
            self.assertTrue(out["upserts"][0]["redacted"])
            self.assertNotIn(B_PHASE, json.dumps(out, default=str))

    def test_comments(self):
        TimeSlotComment.objects.create(
            user=self.borrowed, unit=self.bravo, created_by=self.b_consultant,
            comment="IR on call", start=self.start, end=self.end,
        )
        TimeSlotComment.objects.create(
            user=self.borrowed, unit=self.alpha, created_by=self.a_scheduler,
            comment="Alpha note", start=self.start, end=self.end,
        )
        with ON:
            data = self.schedule(self.a_scheduler).json()
            texts = [c["comment"] for c in data["comments"]]
            self.assertIn("Alpha note", texts)
            self.assertNotIn("IR on call", texts)
            api = json.dumps(self.http(self.a_scheduler).get("/api/v1/timeslot-comments/").json())
            self.assertNotIn("IR on call", api)
            self.assertIn("Alpha note", api)
        with OFF:
            texts = [c["comment"] for c in self.schedule(self.a_scheduler).json()["comments"]]
            self.assertIn("IR on call", texts)

    def test_xlsx_export(self):
        import openpyxl

        url = reverse("user_schedule_export", kwargs={"email": self.borrowed.email})
        with ON:
            resp = self.http(self.a_scheduler).post(url, {
                "start": (self.start - timedelta(days=1)).date().isoformat(),
                "end": (self.end + timedelta(days=3)).date().isoformat(),
            })
            self.assertEqual(resp.status_code, 200)
            book = openpyxl.load_workbook(io.BytesIO(b"".join(resp.streaming_content) if hasattr(resp, "streaming_content") else resp.content))
            cells = [str(c.value) for ws in book.worksheets for row in ws.iter_rows() for c in row if c.value]
            self.assertFalse(any(B_PHASE in c or "Bravo Secret Job" in c for c in cells))
            self.assertIn("Busy", cells)
