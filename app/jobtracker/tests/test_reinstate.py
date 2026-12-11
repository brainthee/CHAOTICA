"""Reinstating lost jobs and cancelled phases."""

from datetime import timedelta

from django.urls import reverse
from django.utils import timezone

from jobtracker.enums import JobStatuses, PhaseStatuses
from jobtracker.models import Job, Phase

from .test_job_phase_cascades import CascadeTestBase


class ReinstateJobTests(CascadeTestBase):
    def setUp(self):
        super().setUp()
        self.http.force_login(self.actor)
        # Cancelled long before the job was lost: stays cancelled.
        self.old_cancel = self._phase(PhaseStatuses.CANCELLED)
        Phase.objects.filter(pk=self.old_cancel.pk).update(
            cancellation_date=timezone.now() - timedelta(days=30)
        )
        self.live = self._phase(PhaseStatuses.PENDING_SCHED)
        self.delivered = self._phase(PhaseStatuses.DELIVERED)
        self._slot(self.live, days_ahead=3)
        self._set_job_status(JobStatuses.SCOPING)
        self.job.to_lost(self.actor)
        self.job.save()
        self.url = reverse(
            "job_update_workflow",
            kwargs={"slug": self.job.slug, "new_state": JobStatuses.SCOPING},
        )

    def test_lost_job_cancelled_its_phases(self):
        self.live.refresh_from_db()
        self.assertEqual(self.live.status, PhaseStatuses.CANCELLED)
        self.assertEqual(list(self.job.phases_cancelled_by_loss()), [self.live])

    def test_reinstate_offered_on_lost_job(self):
        names = [t.name for t in self.job.get_available_status_transitions()]
        self.assertIn("to_reinstate", names)
        resp = self.http.get(self.url)
        self.assertIn("reinstate", resp.json()["html_form"])

    def test_reinstate_requires_reason(self):
        resp = self.http.post(self.url, {"reason": ""})
        self.assertFalse(resp.json().get("form_is_valid", False))
        self.job.refresh_from_db()
        self.assertEqual(self.job.status, JobStatuses.LOST)

    def test_reinstate_restores_job_and_loss_cancelled_phases(self):
        resp = self.http.post(self.url, {"reason": "Client came back"})
        self.assertTrue(resp.json()["form_is_valid"])
        self.job.refresh_from_db()
        self.assertEqual(self.job.status, JobStatuses.SCOPING)
        for phase, expected in (
            (self.live, PhaseStatuses.DRAFT),
            (self.old_cancel, PhaseStatuses.CANCELLED),
            (self.delivered, PhaseStatuses.DELIVERED),
        ):
            phase.refresh_from_db()
            self.assertEqual(phase.status, expected, phase)
        self.live.refresh_from_db()
        self.assertIsNone(self.live.cancellation_date)


    def test_phase_cancelled_after_the_loss_stays_cancelled(self):
        later = self._phase(PhaseStatuses.POSTPONED)
        Phase.objects.filter(pk=later.pk).update(
            status=PhaseStatuses.CANCELLED, cancellation_date=timezone.now() + timedelta(days=2)
        )
        self.assertEqual(list(self.job.phases_cancelled_by_loss()), [self.live])
        self.live.refresh_from_db()
        self.assertTrue(self.live.cancelled_with_job)

    def test_unmarked_legacy_loss_uses_a_bounded_window(self):
        Phase.objects.filter(job=self.job).update(cancelled_with_job=False)
        lost_at = self.job.status_changed_date
        later = self._phase(PhaseStatuses.POSTPONED)
        Phase.objects.filter(pk=later.pk).update(
            status=PhaseStatuses.CANCELLED, cancellation_date=lost_at + timedelta(hours=1)
        )
        self.assertEqual(list(self.job.phases_cancelled_by_loss()), [self.live])

    def test_reinstate_clears_the_marker(self):
        self.http.post(self.url, {"reason": "Client came back"})
        self.live.refresh_from_db()
        self.assertFalse(self.live.cancelled_with_job)


class ReinstatePhaseTests(CascadeTestBase):
    def setUp(self):
        super().setUp()
        self.http.force_login(self.actor)
        self.phase = self._phase(PhaseStatuses.PENDING_SCHED)
        self.phase.to_cancelled(self.actor)
        self.phase.save()

    def _post(self, reason="Back on"):
        url = reverse(
            "phase_update_workflow",
            kwargs={"job_slug": self.job.slug, "slug": self.phase.slug, "new_state": PhaseStatuses.DRAFT},
        )
        return self.http.post(url, {"reason": reason})

    def test_reinstate_on_signed_off_job_goes_to_pending_scheduling(self):
        self._set_job_status(JobStatuses.SCOPING_COMPLETE)
        self.assertTrue(self._post().json()["form_is_valid"])
        self.phase.refresh_from_db()
        self.assertEqual(self.phase.status, PhaseStatuses.PENDING_SCHED)

    def test_reinstate_while_scoping_stays_draft(self):
        self._set_job_status(JobStatuses.SCOPING)
        self._post()
        self.phase.refresh_from_db()
        self.assertEqual(self.phase.status, PhaseStatuses.DRAFT)

    def test_cannot_reinstate_phase_on_lost_job(self):
        self._set_job_status(JobStatuses.LOST)
        self.assertFalse(self._post().json().get("form_is_valid", False))
        self.phase.refresh_from_db()
        self.assertEqual(self.phase.status, PhaseStatuses.CANCELLED)
