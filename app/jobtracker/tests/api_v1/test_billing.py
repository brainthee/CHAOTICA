"""Billing-code API: read scoping + create/update with UI-equivalent perms."""

from django.contrib.auth.models import Permission

from chaotica_utils.models import User
from jobtracker.models import BillingCode

from .helpers import ApiV1TestCase, make_member

LIST = "/api/v1/billing-codes/"


def _grant(user, *codenames):
    """Add global model perms and return a fresh user (guardian caches perms)."""
    for codename in codenames:
        user.user_permissions.add(Permission.objects.get(codename=codename))
    return User.objects.get(pk=user.pk)


class BillingCodeBase(ApiV1TestCase):
    def setUp(self):
        super().setUp()
        # A client-less (internal/WBS) code — reachable by anyone who can view.
        self.internal_code = BillingCode.objects.create(code="INT-001", is_internal=True)
        # A client's code with a job in a unit; reachability depends on the unit.
        self.job = self.make_job()
        self.client_code = BillingCode.objects.create(
            code="CLI-001", client=self.job.client, is_chargeable=True
        )
        self.su = self.as_user(self.superuser)


class BillingCodeReadTests(BillingCodeBase):
    def test_superuser_lists_all(self):
        body = self.su.get(LIST).json()
        codes = {r["code"] for r in body["results"]}
        self.assertIn("INT-001", codes)
        self.assertIn("CLI-001", codes)

    def test_detail_includes_assignments(self):
        body = self.su.get(f"{LIST}{self.internal_code.pk}/").json()
        self.assertIn("assignments", body)
        self.assertEqual(body["code"], "INT-001")

    def test_no_view_perm_is_forbidden(self):
        self.assertEqual(self.as_user(self.normal).get(LIST).status_code, 403)

    def test_read_is_scoped_like_the_ui(self):
        # A viewer who can't reach the client's unit sees only client-less codes.
        viewer = _grant(self.normal, "view_billingcode")
        body = self.as_user(viewer).get(LIST).json()
        codes = {r["code"] for r in body["results"]}
        self.assertIn("INT-001", codes)
        self.assertNotIn("CLI-001", codes)

    def test_read_scope_widens_with_unit_access(self):
        viewer = _grant(self.normal, "view_billingcode")
        viewer = make_member(viewer, self.job.unit)  # can now view jobs in the unit
        codes = {r["code"] for r in self.as_user(viewer).get(LIST).json()["results"]}
        self.assertIn("CLI-001", codes)


class BillingCodeWriteTests(BillingCodeBase):
    def test_create_requires_add_perm(self):
        viewer = _grant(self.normal, "view_billingcode")
        resp = self.as_user(viewer).post(LIST, {"code": "NEW-1"}, format="json")
        self.assertEqual(resp.status_code, 403)

    def test_create_with_add_perm(self):
        creator = _grant(self.normal, "view_billingcode", "add_billingcode")
        resp = self.as_user(creator).post(
            LIST, {"code": "NEW-1", "is_chargeable": True}, format="json"
        )
        self.assertEqual(resp.status_code, 201, resp.content)
        # Response is the read ('detail') shape, not the write echo.
        self.assertIn("assignments", resp.json())
        self.assertTrue(BillingCode.objects.filter(code="NEW-1").exists())

    def test_create_rejects_duplicate_code(self):
        resp = self.su.post(LIST, {"code": "INT-001"}, format="json")
        self.assertEqual(resp.status_code, 400)
        self.assertIn(b"code", resp.content)
        self.assertEqual(BillingCode.objects.filter(code="INT-001").count(), 1)

    def test_update_requires_change_perm(self):
        viewer = _grant(self.normal, "view_billingcode")
        resp = self.as_user(viewer).patch(
            f"{LIST}{self.internal_code.pk}/", {"is_closed": True}, format="json"
        )
        self.assertEqual(resp.status_code, 403)

    def test_update_with_change_perm(self):
        editor = _grant(self.normal, "view_billingcode", "change_billingcode")
        resp = self.as_user(editor).patch(
            f"{LIST}{self.internal_code.pk}/", {"is_closed": True}, format="json"
        )
        self.assertEqual(resp.status_code, 200, resp.content)
        self.internal_code.refresh_from_db()
        self.assertTrue(self.internal_code.is_closed)

    def test_delete_not_exposed(self):
        resp = self.su.delete(f"{LIST}{self.internal_code.pk}/")
        self.assertEqual(resp.status_code, 405)
