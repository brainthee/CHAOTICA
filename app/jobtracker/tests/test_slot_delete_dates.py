"""Deleting a slot re-derives the phase's dates and says how they moved."""

from datetime import timedelta

from constance import config
from django.urls import reverse

from jobtracker.enums import PhaseStatuses

from .test_job_phase_cascades import CascadeTestBase


class SlotDeleteDatesTests(CascadeTestBase):
    def setUp(self):
        super().setUp()
        self.http.force_login(self.actor)
        self.phase = self._phase(PhaseStatuses.PENDING_SCHED, number_of_reports=1)
        self.early = self._slot(self.phase, days_ahead=1)
        self.late = self._slot(self.phase, days_ahead=8)
        self.phase.refresh_from_db()

    def test_model_delete_recalculates_dates(self):
        self.assertEqual(
            self.phase.due_to_techqa,
            self.late.end.date() + timedelta(days=config.DAYS_TO_TQA),
        )
        self.late.delete()
        self.phase.refresh_from_db()
        self.assertEqual(
            self.phase.due_to_techqa,
            self.early.end.date() + timedelta(days=config.DAYS_TO_TQA),
        )

    def test_delete_view_reports_new_dates(self):
        url = reverse("delete_scheduler_slot", kwargs={"pk": self.late.pk})
        resp = self.http.post(url, HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        data = resp.json()
        self.assertTrue(data["form_is_valid"])
        self.assertEqual(len(data["date_changes"]), 1)
        line = data["date_changes"][0]
        self.assertIn(self.phase.get_id(), line)
        self.assertIn("Tech QA", line)
        # Shown by the modal from the JSON, not queued for a later page.
        self.assertEqual(list(resp.wsgi_request._messages), [])

    def test_non_ajax_delete_queues_message(self):
        url = reverse("delete_scheduler_slot", kwargs={"pk": self.late.pk})
        resp = self.http.post(url)
        msgs = [str(m) for m in resp.wsgi_request._messages]
        self.assertTrue(any(m.startswith("Dates updated for") for m in msgs), msgs)

    def test_set_dates_unchanged_means_no_message(self):
        self.phase.due_to_techqa_set = self.phase.due_to_techqa
        self.phase.due_to_presqa_set = self.phase.due_to_presqa
        self.phase.desired_delivery_date = self.phase.delivery_date
        self.phase.save()
        url = reverse("delete_scheduler_slot", kwargs={"pk": self.late.pk})
        data = self.http.post(url, HTTP_X_REQUESTED_WITH="XMLHttpRequest").json()
        self.assertEqual(data["date_changes"], [])

    def test_phase_clear_tool_reports_dates(self):
        url = reverse(
            "phase_schedule_clear",
            kwargs={"job_slug": self.job.slug, "slug": self.phase.slug},
        )
        data = self.http.post(url, {"clear_type": "all"}).json()
        self.assertEqual(data["deleted"], 2)
        self.assertIn("not set", data["date_changes"][0])
