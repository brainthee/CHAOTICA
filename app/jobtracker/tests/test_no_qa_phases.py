"""Phases with no reports, or whose report is left on client site, don't go
through QA in Chaotica: no QA buttons, no way in via the bulk tools, and a way
out (Set as Completed) for any that are already sitting in a QA status."""

import json

from django.test import Client as TestClient, TestCase
from django.urls import reverse

from chaotica_utils.models import User
from jobtracker.enums import JobStatuses, PhaseStatuses
from jobtracker.models import Client, Job, OrganisationalUnit, Phase

QA_TRANSITIONS = {
    "to_pending_tech_qa",
    "to_tech_qa",
    "to_tech_qa_updates",
    "to_pending_pres_qa",
    "to_pres_qa",
    "to_pres_qa_updates",
}


class NoQaPhaseTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser(email="root@test.com", password="pw")
        self.unit = OrganisationalUnit.objects.create(name="Unit")
        self.job = Job.objects.create(
            unit=self.unit,
            client=Client.objects.create(name="Client"),
            title="Job",
            created_by=self.admin,
            account_manager=self.admin,
        )
        Job.objects.filter(pk=self.job.pk).update(status=JobStatuses.IN_PROGRESS)

    def _phase(self, status, **fields):
        phase = Phase.objects.create(job=self.job, title="P", **fields)
        Phase.objects.filter(pk=phase.pk).update(status=status)
        phase.refresh_from_db()
        return phase

    def _names(self, phase):
        return {t.name for t in phase.get_available_status_transitions()}

    def _client(self):
        client = TestClient(HTTP_HOST="localhost")
        client.force_login(self.admin)
        return client

    def test_no_qa_buttons_when_qa_not_tracked(self):
        for fields in ({"number_of_reports": 0}, {"report_to_be_left_on_client_site": True}):
            phase = self._phase(PhaseStatuses.IN_PROGRESS, **fields)
            names = self._names(phase)
            self.assertNotIn("to_pending_tech_qa", names, fields)
            self.assertIn("to_completed", names, fields)
            self.assertFalse(phase.can_proceed_to_pending_tech_qa())

    def test_phase_with_reports_still_offers_qa(self):
        phase = self._phase(PhaseStatuses.IN_PROGRESS, number_of_reports=1)
        self.assertIn("to_pending_tech_qa", self._names(phase))

    def test_stuck_in_qa_can_only_be_completed(self):
        for status in PhaseStatuses.QA_STATUSES:
            phase = self._phase(status, report_to_be_left_on_client_site=True)
            names = self._names(phase)
            self.assertFalse(names & QA_TRANSITIONS, status)
            self.assertIn("to_completed", names, status)
            self.assertTrue(phase.can_to_completed(), status)

    def test_phase_needing_qa_cannot_skip_it(self):
        phase = self._phase(PhaseStatuses.PENDING_TQA, number_of_reports=1)
        self.assertNotIn("to_completed", self._names(phase))
        self.assertIn("to_tech_qa", self._names(phase))

    def test_bulk_workflow_refuses_qa_with_reason(self):
        phase = self._phase(PhaseStatuses.IN_PROGRESS, number_of_reports=0)
        resp = self._client().post(
            reverse(
                "phases_bulk_workflow_execute",
                args=[self.job.slug, PhaseStatuses.PENDING_TQA],
            ),
            {"phase_ids[]": [phase.pk]},
        )
        data = json.loads(resp.content)
        self.assertEqual(data["success_count"], 0)
        self.assertIn("QA isn't tracked", " ".join(data["failures"][0]["reasons"]))
        phase.refresh_from_db()
        self.assertEqual(phase.status, PhaseStatuses.IN_PROGRESS)

    def test_bulk_qa_assignment_skips_untracked_phases(self):
        untracked = self._phase(PhaseStatuses.COMPLETED, number_of_reports=0)
        tracked = self._phase(PhaseStatuses.COMPLETED, number_of_reports=1)
        client = self._client()

        modal = client.get(reverse("phases_bulk_qa_modal", args=[self.job.slug]))
        self.assertEqual(list(modal.context["phases"]), [tracked])

        reviewer = User.objects.create_user(email="qa@test.com", password="pw")
        from jobtracker.models import OrganisationalUnitMember
        from guardian.shortcuts import assign_perm

        OrganisationalUnitMember.objects.create(unit=self.unit, member=reviewer)
        assign_perm("jobtracker.can_tqa_jobs", reviewer, self.unit)
        client.post(
            reverse("phases_bulk_qa_execute", args=[self.job.slug]),
            {"phase_ids[]": [untracked.pk, tracked.pk], "techqa_by": reviewer.pk},
        )
        untracked.refresh_from_db()
        tracked.refresh_from_db()
        self.assertIsNone(untracked.techqa_by)
        self.assertEqual(tracked.techqa_by, reviewer)
