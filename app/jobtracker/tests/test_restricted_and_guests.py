"""Phase 7 of docs/planning/unit_silos.md (with UNIT_SILOS_ENABLED on):
restricted clients are hidden from people not involved with them, and
guests only see the phases they're on."""

import json

from constance.test import override_config
from django.contrib.auth.models import Permission
from django.urls import reverse

from chaotica_utils.models import User
from chaotica_utils.selectors.search import site_search
from jobtracker.enums import PhaseStatuses
from jobtracker.job_visibility import can_view_job, can_view_phase, visible_jobs, visible_phases
from jobtracker.models import BillingCode, Client, Job, OrganisationalUnitMember, Phase
from jobtracker.silo import can_see_client, visible_clients
from jobtracker.utils import SlotDetailVisibility

from .test_access_matrix import AccessMatrixBase, _role

ON = override_config(UNIT_SILOS_ENABLED=True)
OFF = override_config(UNIT_SILOS_ENABLED=False)
SECRET = "Secret Client"


class RestrictedClientBase(AccessMatrixBase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.secret = Client.objects.create(name=SECRET, is_restricted=True)
        cls.job_s = Job.objects.create(
            unit=cls.bravo, client=cls.secret, title="Secret Job",
            created_by=cls.root, account_manager=cls.root,
        )
        cls.phase_s = Phase.objects.create(
            job=cls.job_s, title="Secret Phase", status=PhaseStatuses.SCHEDULED_CONFIRMED
        )
        # A Bravo colleague with a unit role but no involvement.
        cls.b2 = User.objects.create_user(email="b2@test.com", password="pw12345")
        cls.b2.groups.add(cls.a_consultant.groups.first())
        m = OrganisationalUnitMember.objects.create(unit=cls.bravo, member=cls.b2)
        m.roles.add(_role("Consultant"))
        cls.b2 = User.objects.get(pk=cls.b2.pk)
        cls.code = BillingCode.objects.create(code="SECRET-1", client=cls.secret)


class RestrictedClientTests(RestrictedClientBase):

    def test_flag_off_changes_nothing(self):
        with OFF:
            self.assertTrue(can_see_client(self.b2, self.secret))
            self.assertTrue(can_view_job(self.b2, self.job_s))
            self.assertEqual(self.http(self.b2).get(reverse("client_detail", kwargs={"slug": self.secret.slug})).status_code, 200)

    def test_hidden_from_the_uninvolved(self):
        with ON:
            c = self.http(self.b2)
            self.assertNotIn(self.secret, visible_clients(self.b2, Client.objects.all()))
            self.assertEqual(c.get(reverse("client_detail", kwargs={"slug": self.secret.slug})).status_code, 404)
            self.assertEqual(c.get(reverse("client_update", kwargs={"slug": self.secret.slug})).status_code, 404)
            self.assertNotContains(c.get(reverse("client_list")), SECRET)
            self.assertNotIn(SECRET, c.get(reverse("client-autocomplete"), {"term": "Secret"}).content.decode())
            # Its job, even in the colleague's own unit.
            self.assertFalse(can_view_job(self.b2, self.job_s))
            self.assertFalse(visible_jobs(self.b2).filter(pk=self.job_s.pk).exists())
            self.assertEqual(c.get(reverse("job_detail", kwargs={"slug": self.job_s.slug})).status_code, 404)
            found = site_search(self.b2, "secret")
            self.assertEqual(found["clients"], [])
            self.assertNotIn(self.job_s, found["jobs"])
            self.assertNotIn(self.code, BillingCode.objects.for_user(self.b2))
            self.assertNotIn(SECRET, json.dumps(c.get("/api/v1/clients/").json()))
            self.assertNotIn(SECRET, json.dumps(c.get("/api/v1/jobs/").json()))

    def test_not_even_with_access_to_all_silos(self):
        self.b2.user_permissions.add(Permission.objects.get(codename="view_all_silos"))
        with ON:
            self.assertFalse(can_see_client(User.objects.get(pk=self.b2.pk), self.secret))

    def test_involved_people_see_it(self):
        with ON:
            # The job team (booked on it)...
            self._slot(self.b2, self.phase_s, days=3)
            self.assertTrue(can_see_client(self.b2, self.secret))
            self.assertTrue(can_view_job(self.b2, self.job_s))
            self.assertEqual(self.http(self.b2).get(reverse("client_detail", kwargs={"slug": self.secret.slug})).status_code, 200)
            # ...the client's account managers, and superusers.
            self.secret.account_managers.add(self.a_consultant)
            self.assertTrue(can_see_client(self.a_consultant, self.secret))
            self.assertTrue(can_see_client(self.root, self.secret))

    def test_bookings_on_it_are_busy(self):
        slot = self._slot(self.b_consultant, self.phase_s, days=3)
        with ON:
            # b_consultant's Bravo colleague sees their schedule, not the client.
            vis = SlotDetailVisibility(self.b2)
            self.assertFalse(vis.sees(slot))

    def test_notifications_skip_the_uninvolved(self):
        from notifications.utils import _drop_uninvolved_recipients

        with ON:
            recipients, emails = _drop_uninvolved_recipients(self.job_s, [self.b2, self.root], [self.b2])
            self.assertEqual(recipients, [self.root])
            self.assertEqual(emails, [])

    def test_reports_skip_it(self):
        from reporting.services.data_service import DataService

        with ON:
            qs = DataService._apply_permission_filter(Job.objects.all(), None, self.b2)
            self.assertNotIn(self.job_s, qs)


class GuestPhaseBase(AccessMatrixBase):
    """borrowed is booked on phase_b of job B; job B gets a second phase."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.phase_b3 = Phase.objects.create(
            job=cls.job_b, title="Bravo Third Phase", status=PhaseStatuses.SCHEDULED_CONFIRMED
        )
        cls.b3_slot = cls._make_slot(cls.b_consultant, cls.phase_b3, days=2)


class GuestPhaseTests(GuestPhaseBase):

    def test_flag_off_guests_see_every_phase(self):
        with OFF:
            self.assertTrue(can_view_phase(self.borrowed, self.phase_b3))

    def test_guests_see_only_their_phases(self):
        with ON:
            self.assertTrue(can_view_phase(self.borrowed, self.phase_b))
            self.assertFalse(can_view_phase(self.borrowed, self.phase_b3))
            ids = set(visible_phases(self.borrowed).values_list("pk", flat=True))
            self.assertIn(self.phase_b.pk, ids)
            self.assertNotIn(self.phase_b3.pk, ids)
            c = self.http(self.borrowed)
            url = reverse("phase_detail", kwargs={"job_slug": self.job_b.slug, "slug": self.phase_b3.slug})
            self.assertEqual(c.get(url).status_code, 403)
            url = reverse("phase_detail", kwargs={"job_slug": self.job_b.slug, "slug": self.phase_b.slug})
            self.assertEqual(c.get(url).status_code, 200)

    def test_other_phases_are_masked_on_the_job_page(self):
        with ON:
            resp = self.http(self.borrowed).get(reverse("job_detail", kwargs={"slug": self.job_b.slug}))
            self.assertEqual(resp.status_code, 200)
            self.assertIn(self.phase_b3.pk, resp.context["masked_phase_ids"])
            self.assertNotContains(resp, "Bravo Third Phase")
            self.assertContains(resp, "Not shared with you")

    def test_bookings_on_other_phases_are_busy(self):
        with ON:
            vis = SlotDetailVisibility(User.objects.get(pk=self.borrowed.pk))
            self.assertTrue(vis.sees(self.b_slot))  # their phase
            self.assertFalse(vis.sees(self.b3_slot))

    def test_job_level_roles_see_every_phase(self):
        self.job_b.account_manager = self.a_consultant
        self.job_b.save()
        with ON:
            self.assertTrue(can_view_phase(self.a_consultant, self.phase_b3))
            self.assertTrue(can_view_phase(self.b_consultant, self.phase_b3))  # unit role


class ReviewFollowUpTests(RestrictedClientBase):
    """Gaps found by the Phase 9 security review."""

    def test_unit_board_and_jobs_tab(self):
        with ON:
            c = self.http(self.b2)
            for name in ("orgunit_jobs_partial", "orgunit_board_partial"):
                body = c.get(reverse(name, kwargs={"slug": self.bravo.slug})).content.decode()
                self.assertNotIn(SECRET, body, name)
                self.assertNotIn(str(self.job_s.slug), body, name)

    def test_alarms_and_dashboard_queues(self):
        from jobtracker.alarms import build_alarms

        with ON:
            for key, qs in build_alarms(self.b2).items():
                model = qs.model.__name__
                pks = set(qs.values_list("pk", flat=True))
                self.assertNotIn(self.job_s.pk if model == "Job" else self.phase_s.pk, pks, key)

    def test_projects(self):
        from jobtracker.models import Project

        project = Project.objects.create(title="Secret retainer", client=self.secret, created_by=self.root)
        with ON:
            c = self.http(self.b2)
            self.assertNotContains(c.get(reverse("project_list")), "Secret retainer")
            self.assertEqual(c.get(reverse("project_detail", kwargs={"slug": project.slug})).status_code, 404)

    def test_onboarded_to_filter(self):
        from jobtracker.forms import SchedulerFilter

        with ON:
            form = SchedulerFilter(user=self.b2)
            self.assertNotIn(self.secret, form.fields["onboarded_to"].queryset)

    def test_job_client_picker(self):
        from jobtracker.forms import JobContactsSectionForm

        with ON:
            form = JobContactsSectionForm(instance=self.job_b, user=self.b2)
            self.assertNotIn(self.secret, form.fields["client"].queryset)

    def test_merging_keeps_the_restriction(self):
        other = Client.objects.create(name="Open Client")
        other.merge(self.secret)
        other.refresh_from_db()
        self.assertTrue(other.is_restricted)

    def test_direct_job_grant_is_involvement(self):
        from guardian.shortcuts import assign_perm

        assign_perm("jobtracker.view_job", self.b2, self.job_s)
        with ON:
            self.assertTrue(can_view_job(User.objects.get(pk=self.b2.pk), self.job_s))
            self.assertEqual(
                self.http(User.objects.get(pk=self.b2.pk)).get(
                    reverse("job_detail", kwargs={"slug": self.job_s.slug})
                ).status_code,
                200,
            )


class GuestJobWideTests(GuestPhaseBase):
    def test_job_wide_schedule_views_need_the_whole_job(self):
        c = self.http(self.borrowed)
        with ON:
            self.assertEqual(c.get(reverse("job_schedule", kwargs={"slug": self.job_b.slug})).status_code, 403)
            self.assertEqual(c.get(reverse("job_schedule_export", kwargs={"slug": self.job_b.slug})).status_code, 403)
            url = reverse("phase_schedule", kwargs={"job_slug": self.job_b.slug, "slug": self.phase_b.slug})
            self.assertEqual(c.get(url).status_code, 200)
            self.assertEqual(
                c.get("/api/v1/phases/{}/schedule/".format(self.phase_b.pk), self.window()).status_code, 200
            )
            self.assertEqual(
                c.get("/api/v1/phases/{}/schedule/".format(self.phase_b3.pk), self.window()).status_code, 404
            )
        with OFF:
            self.assertEqual(c.get(reverse("job_schedule", kwargs={"slug": self.job_b.slug})).status_code, 200)
