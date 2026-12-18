"""Lost/cancelled/deleted/archived work can't have people assigned to it."""

from django.template.loader import render_to_string
from django.urls import reverse

from jobtracker.enums import JobStatuses, PhaseStatuses

from .test_job_phase_cascades import CascadeTestBase


class DeadEndAssignTests(CascadeTestBase):
    def setUp(self):
        super().setUp()
        self.http.force_login(self.actor)

    def _phase_url(self, phase, field="project_lead"):
        return reverse(
            "assign_phase_field",
            kwargs={"job_slug": self.job.slug, "slug": phase.slug, "field": field},
        )

    def test_flags(self):
        live = self._phase(PhaseStatuses.PENDING_SCHED)
        postponed = self._phase(PhaseStatuses.POSTPONED)
        cancelled = self._phase(PhaseStatuses.CANCELLED)
        self.assertFalse(live.is_dead_end)
        self.assertFalse(postponed.is_dead_end)
        self.assertTrue(cancelled.is_dead_end)
        self.assertFalse(self.job.is_dead_end)
        self._set_job_status(JobStatuses.LOST)
        live.refresh_from_db()
        self.assertTrue(self.job.is_dead_end)
        self.assertTrue(live.is_dead_end)

    def test_cancelled_phase_refuses_assignment(self):
        phase = self._phase(PhaseStatuses.CANCELLED)
        self.assertEqual(self.http.get(self._phase_url(phase)).status_code, 403)
        resp = self.http.post(self._phase_url(phase), {"user": self.actor.pk})
        self.assertEqual(resp.status_code, 403)
        phase.refresh_from_db()
        self.assertIsNone(phase.project_lead)

    def test_lost_job_refuses_assignment(self):
        self._set_job_status(JobStatuses.LOST)
        url = reverse("assign_job_field", kwargs={"slug": self.job.slug, "field": "account_manager"})
        self.assertEqual(self.http.get(url).status_code, 403)

    def test_live_phase_still_assignable(self):
        phase = self._phase(PhaseStatuses.PENDING_SCHED)
        self.assertEqual(self.http.get(self._phase_url(phase)).status_code, 200)

    def test_table_blanks_assign_link(self):
        phase = self._phase(PhaseStatuses.CANCELLED)
        html = render_to_string("partials/phase/phase_list_table.html", {"phases": [phase]})
        self.assertNotIn(self._phase_url(phase), html)
        live = self._phase(PhaseStatuses.PENDING_SCHED)
        html = render_to_string("partials/phase/phase_list_table.html", {"phases": [live]})
        self.assertIn(self._phase_url(live), html)
