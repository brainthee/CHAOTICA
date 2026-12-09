"""The one job-visibility rule (P6, jobtracker.job_visibility): every clause
checked through can_view_job AND visible_jobs, so they can't drift apart, and
the surfaces that used to apply their own version."""

import json

from django.contrib.auth.models import Permission
from django.urls import reverse
from guardian.shortcuts import assign_perm

from chaotica_utils.models import User
from chaotica_utils.selectors.search import resolve_goto, site_search
from jobtracker.enums import JobStatuses
from jobtracker.job_visibility import can_view_job, visible_jobs, visible_phases
from jobtracker.models import Job

from .test_access_matrix import AccessMatrixBase


class JobVisibilityTests(AccessMatrixBase):
    def assertSees(self, user, job, expected=True):
        user = User.objects.get(pk=user.pk)
        self.assertEqual(can_view_job(user, job), expected, "can_view_job")
        self.assertEqual(
            visible_jobs(user).filter(pk=job.pk).exists(), expected, "visible_jobs"
        )

    def test_unit_role(self):
        self.assertSees(self.a_consultant, self.job_a)
        self.assertSees(self.a_consultant, self.job_b, False)

    def test_guest_on_the_team(self):
        self.assertSees(self.borrowed, self.job_b)
        self.assertSees(self.borrowed, self.job_b2, False)

    def test_creator_and_scope_signer(self):
        self.job_b2.created_by = self.a_consultant
        self.job_b2.save()
        self.assertSees(self.a_consultant, self.job_b2)
        self.job_b.scoped_signed_off_by = self.a_scheduler
        self.job_b.save()
        self.assertSees(self.a_scheduler, self.job_b)

    def test_direct_grant_on_the_job(self):
        assign_perm("jobtracker.view_job", self.a_consultant, self.job_b2)
        self.assertSees(self.a_consultant, self.job_b2)

    def test_a_global_grant_doesnt_cross_units(self):
        self.a_consultant.user_permissions.add(
            Permission.objects.get(codename="can_view_jobs", content_type__app_label="jobtracker")
        )
        self.assertSees(self.a_consultant, self.job_b2, False)

    def test_superuser(self):
        self.assertSees(self.root, self.job_b2)

    def test_deleted_jobs_leave_the_lists_only(self):
        Job.objects.filter(pk=self.job_a.pk).update(status=JobStatuses.DELETED)
        job = Job.objects.get(pk=self.job_a.pk)
        u = User.objects.get(pk=self.a_consultant.pk)
        self.assertTrue(can_view_job(u, job))
        self.assertFalse(visible_jobs(u).filter(pk=job.pk).exists())
        self.assertFalse(visible_phases(u).filter(pk=self.phase_a.pk).exists())

    def test_phases_follow_their_job(self):
        u = User.objects.get(pk=self.borrowed.pk)
        ids = set(visible_phases(u).values_list("pk", flat=True))
        self.assertIn(self.phase_b.pk, ids)
        self.assertNotIn(self.phase_b2.pk, ids)


class GuestSurfacesTests(AccessMatrixBase):
    """A guest finds the job they're on everywhere the job's unit can."""

    def test_job_list(self):
        resp = self.http(self.borrowed).get(reverse("job_list"))
        self.assertIn(self.job_b, list(resp.context["object_list"]))
        self.assertNotIn(self.job_b2, list(resp.context["object_list"]))

    def test_autocompletes(self):
        c = self.http(self.borrowed)
        ids = [r["id"] for r in json.loads(c.get(reverse("job-autocomplete")).content)["results"]]
        self.assertIn(self.job_b.pk, ids)
        self.assertNotIn(self.job_b2.pk, ids)
        ids = [r["id"] for r in json.loads(c.get(reverse("phase-autocomplete")).content)["results"]]
        self.assertIn(self.phase_b.pk, ids)
        self.assertNotIn(self.phase_b2.pk, ids)

    def test_search_and_goto(self):
        u = User.objects.get(pk=self.borrowed.pk)
        found = site_search(u, "bravo")
        self.assertEqual(found["jobs"], [self.job_b])
        self.assertEqual(found["phases"], [self.phase_b])
        self.assertEqual(resolve_goto(u, str(self.job_b.id)), self.job_b)
        self.assertIsNone(resolve_goto(u, str(self.job_b2.id)))

    def test_schedule_pages(self):
        c = self.http(self.borrowed)
        self.assertEqual(c.get(reverse("job_schedule", kwargs={"slug": self.job_b.slug})).status_code, 200)
        self.assertEqual(
            c.get(reverse("phase_schedule", kwargs={"job_slug": self.job_b.slug, "slug": self.phase_b.slug})).status_code,
            200,
        )
        self.assertEqual(c.get(reverse("job_schedule", kwargs={"slug": self.job_b2.slug})).status_code, 403)
