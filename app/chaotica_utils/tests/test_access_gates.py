"""Single-view access gates found by the URL inventory (Phase 1 of
docs/planning/unit_silos.md): L11, B1, B2, R1."""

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
