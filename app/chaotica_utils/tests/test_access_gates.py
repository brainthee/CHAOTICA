"""Single-view access gates found by the URL inventory (Phase 1 of
docs/planning/unit_silos.md): L11, B1, B2, R1."""

import uuid

from constance.test import override_config
from django.test import TestCase, Client
from django.urls import reverse

from chaotica_utils.models import User


class GateBase(TestCase):
    def setUp(self):
        super().setUp()
        # The first user is auto-promoted to superuser; burn it.
        User.objects.create_user(email="root@test.com", password="pw12345")
        self.nobody = User.objects.create_user(email="nobody@test.com", password="pw12345")
        self.nobody.groups.clear()
        self.nobody.user_permissions.clear()

    def http(self, user=None):
        c = Client(HTTP_HOST="localhost")
        if user:
            c.force_login(user)
        return c

    def grant(self, user, perm):
        from guardian.shortcuts import assign_perm

        assign_perm(perm, user)
        return User.objects.get(pk=user.pk)


class JobLevelListTests(GateBase):
    """L11: the job level list needs a signed-in user."""

    def test_signed_out_is_sent_to_sign_in(self):
        resp = self.http().get(reverse("job_level_list"))
        self.assertEqual(resp.status_code, 302)
        self.assertIn(reverse("login"), resp["Location"])

    def test_signed_in_user_can_read_it(self):
        self.assertEqual(self.http(self.nobody).get(reverse("job_level_list")).status_code, 200)


class PhaseFeedbackGateTests(GateBase):
    """B1: editing / deleting feedback is for its signed-in author only."""

    def setUp(self):
        super().setUp()
        from jobtracker.models import Client as ClientModel, Feedback, Job, OrganisationalUnit, Phase

        unit = OrganisationalUnit.objects.create(name="Unit")
        root = User.objects.get(email="root@test.com")
        job = Job.objects.create(unit=unit, client=ClientModel.objects.create(name="C"),
                                 title="J", created_by=root, account_manager=root)
        self.phase = Phase.objects.create(job=job, title="P")
        self.author = User.objects.create_user(email="author@test.com", password="pw12345")
        self.feedback = Feedback.objects.create(phase=self.phase, author=self.author, body="Good")

    def url(self, name, job_slug=None):
        return reverse(name, kwargs={
            "job_slug": job_slug or self.phase.job.slug, "slug": self.phase.slug, "pk": self.feedback.pk,
        })

    def test_signed_out_is_sent_to_sign_in(self):
        for name in ("phase_feedback_edit", "phase_feedback_delete"):
            resp = self.http().get(self.url(name))
            self.assertEqual(resp.status_code, 302, name)
            resp = self.http().post(self.url(name), {"body": "x"})
            self.assertEqual(resp.status_code, 302, name)
        self.assertTrue(type(self.feedback).objects.filter(pk=self.feedback.pk).exists())

    def test_someone_else_cant_touch_it(self):
        for name in ("phase_feedback_edit", "phase_feedback_delete"):
            self.assertEqual(self.http(self.nobody).post(self.url(name), {"body": "x"}).status_code, 404)
        self.feedback.refresh_from_db()
        self.assertEqual(self.feedback.body, "Good")

    def test_job_slug_must_match(self):
        resp = self.http(self.author).get(self.url("phase_feedback_edit", job_slug=str(uuid.uuid4())))
        self.assertEqual(resp.status_code, 404)

    def test_author_can_edit_and_delete(self):
        c = self.http(self.author)
        self.assertEqual(c.get(self.url("phase_feedback_edit")).status_code, 200)
        self.assertEqual(c.post(self.url("phase_feedback_delete")).status_code, 200)
        self.assertFalse(type(self.feedback).objects.filter(pk=self.feedback.pk).exists())


class ReportCategoryGateTests(GateBase):
    """B2: creating report categories needs ``reporting.add_reportcategory``."""

    def test_user_without_permission_is_refused(self):
        from reporting.models import ReportCategory

        resp = self.http(self.nobody).post(reverse("reporting:create_category"), {"name": "Mine"})
        self.assertEqual(resp.status_code, 403)
        self.assertFalse(ReportCategory.objects.filter(name="Mine").exists())

    def test_get_isnt_a_page(self):
        user = self.grant(self.nobody, "reporting.add_reportcategory")
        self.assertEqual(self.http(user).get(reverse("reporting:create_category")).status_code, 405)

    def test_permission_holder_can_create(self):
        from reporting.models import ReportCategory

        user = self.grant(self.nobody, "reporting.add_reportcategory")
        resp = self.http(user).post(reverse("reporting:create_category"), {"name": "Mine"})
        self.assertEqual(resp.status_code, 302)
        self.assertTrue(ReportCategory.objects.filter(name="Mine").exists())


class InviteGateTests(GateBase):
    """R1: inviting someone needs the user-management permission."""

    def post(self, user):
        return self.http(user).post(reverse("user_invite"), {"invited_email": "new@test.com"})

    def test_user_without_permission_is_refused(self):
        from chaotica_utils.models import UserInvitation

        self.assertEqual(self.http(self.nobody).get(reverse("user_invite")).status_code, 403)
        self.assertEqual(self.post(self.nobody).status_code, 403)
        self.assertFalse(UserInvitation.objects.exists())

    def test_user_manager_can_invite(self):
        user = self.grant(self.nobody, "chaotica_utils.manage_user")
        self.assertEqual(self.http(user).get(reverse("user_invite")).status_code, 200)

    @override_config(INVITE_ENABLED=False)
    def test_switched_off_refuses_everyone(self):
        user = self.grant(self.nobody, "chaotica_utils.manage_user")
        self.assertEqual(self.http(user).get(reverse("user_invite")).status_code, 403)
