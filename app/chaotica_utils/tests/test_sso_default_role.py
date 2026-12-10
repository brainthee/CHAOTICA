"""SSO sign-ins get the default site role only when the setting says so."""

from constance.test import override_config
from django.conf import settings
from django.test import TestCase
from django_auth_adfs.signals import post_authenticate

from chaotica_utils.enums import GlobalRoles
from chaotica_utils.models import AuditEvent, Group, User


def _group(role):
    return Group.objects.get(name=settings.GLOBAL_GROUP_PREFIX + dict(GlobalRoles.CHOICES)[role])


class SsoDefaultRoleTests(TestCase):
    def setUp(self):
        # First user is auto-promoted to superuser: keep it out of the way.
        User.objects.create_user(email="root@test.com", password="pw12345")
        self.person = User.objects.create_user(email="sso@test.com", password="pw12345")
        self.assertFalse(self.person.groups.exists())

    def _sign_in(self):
        post_authenticate.send(sender=None, user=self.person, claims={}, adfs_response=None)

    def test_off_by_default(self):
        self._sign_in()
        self.assertFalse(self.person.groups.exists())

    def test_on_grants_the_default_role(self):
        with override_config(SSO_GRANT_DEFAULT_ROLE=True):
            self._sign_in()
        self.assertEqual(list(self.person.groups.all()), [_group(GlobalRoles.USER)])
        self.assertTrue(AuditEvent.objects.filter(message__icontains="default site role").exists())

    def test_never_changes_an_existing_role(self):
        self.person.groups.add(_group(GlobalRoles.SALES_MEMBER))
        with override_config(SSO_GRANT_DEFAULT_ROLE=True):
            self._sign_in()
        self.assertEqual(list(self.person.groups.all()), [_group(GlobalRoles.SALES_MEMBER)])
