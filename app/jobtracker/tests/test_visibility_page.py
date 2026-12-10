"""Phase 8 of docs/planning/unit_silos.md: the job / phase Visibility page,
and policy.explain agreeing with the enforced rules."""

from constance.test import override_config
from django.urls import reverse

from chaotica_utils.models import User
from jobtracker.enums import PhaseStatuses
from jobtracker.job_visibility import can_view_job, can_view_phase
from jobtracker.models import Client, Job, OrganisationalUnitMember, Phase
from jobtracker.policy import PolicyContext

from .test_access_matrix import AccessMatrixBase, _role

ON = override_config(UNIT_SILOS_ENABLED=True)


class VisibilityPageTests(AccessMatrixBase):
    def setUp(self):
        super().setUp()
        self.manager = User.objects.create_user(email="b.manager@test.com", password="pw12345")
        m = OrganisationalUnitMember.objects.create(unit=self.bravo, member=self.manager)
        m.roles.add(_role("Manager"))
        self.manager = User.objects.get(pk=self.manager.pk)
        self.url = reverse("job_visibility", kwargs={"slug": self.job_b.slug})

    def test_who_may_open_it(self):
        self.assertEqual(self.http(self.root).get(self.url).status_code, 200)
        self.assertEqual(self.http(self.manager).get(self.url).status_code, 200)
        self.assertEqual(self.http(self.b_consultant).get(self.url).status_code, 403)
        self.assertEqual(self.http(self.borrowed).get(self.url).status_code, 403)
        self.assertEqual(self.http(self.a_consultant).get(self.url).status_code, 403)

    def test_it_lists_people_and_reasons(self):
        resp = self.http(self.manager).get(self.url)
        openers = {r["user"].pk: r for r in resp.context["openers"]}
        self.assertIn(self.b_consultant.pk, openers)
        self.assertIn(self.borrowed.pk, openers)
        viewers = {r["user"].pk for r in resp.context["viewers"]}
        self.assertIn(self.a_scheduler.pk, viewers)  # sees borrowed's schedule
        self.assertContains(resp, "Consultant in Bravo")

    def test_job_page_links_to_it(self):
        resp = self.http(self.manager).get(reverse("job_detail", kwargs={"slug": self.job_b.slug}))
        self.assertContains(resp, self.url)
        resp = self.http(self.b_consultant).get(reverse("job_detail", kwargs={"slug": self.job_b.slug}))
        self.assertNotContains(resp, self.url)

    def test_phase_page(self):
        url = reverse("phase_visibility", kwargs={"job_slug": self.job_b.slug, "slug": self.phase_b.slug})
        self.assertEqual(self.http(self.manager).get(url).status_code, 200)


class ExplainAgreesTests(AccessMatrixBase):
    """explain() lists exactly the people the enforced rules let in."""

    def setUp(self):
        super().setUp()
        self.phase_b3 = Phase.objects.create(
            job=self.job_b, title="Third", status=PhaseStatuses.SCHEDULED_CONFIRMED
        )
        secret = Client.objects.create(name="Secret Client", is_restricted=True)
        self.job_s = Job.objects.create(
            unit=self.bravo, client=secret, title="Secret Job",
            created_by=self.root, account_manager=self.root,
        )

    def openers(self, obj):
        return {r["user"].pk for r in PolicyContext(self.root).explain(obj) if r["job_access"]}

    def test_with_silos_on(self):
        with ON:
            users = list(User.objects.filter(is_active=True))
            for obj in (self.job_b, self.job_s):
                self.assertEqual(self.openers(obj), {u.pk for u in users if can_view_job(u, obj)}, obj)
            for phase in (self.phase_b, self.phase_b3):
                self.assertEqual(
                    self.openers(phase), {u.pk for u in users if can_view_phase(u, phase)}, phase
                )
            self.assertNotIn(self.borrowed.pk, self.openers(self.phase_b3))
            self.assertNotIn(self.b_consultant.pk, self.openers(self.job_s))
