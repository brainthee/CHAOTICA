"""Phase 3 of docs/planning/unit_silos.md: unit categories, per-user
view_all_silos, Client.is_restricted and comment authorship (no enforcement
yet - that's Phases 5 and 7)."""

import json
from datetime import timedelta

from django.conf import settings
from django.contrib.auth.models import Permission
from django.urls import reverse

from chaotica_utils.enums import GlobalRoles
from chaotica_utils.models import AuditEvent, Group, User
from jobtracker.forms import ClientForm, OrganisationalUnitForm
from jobtracker.models import InheritMode, OrganisationalUnitMember, TimeSlotComment, UnitCategory

from .test_access_matrix import AccessMatrixBase, _role


def _global_group(role):
    grp = Group.objects.get(name=settings.GLOBAL_GROUP_PREFIX + dict(GlobalRoles.CHOICES)[role])
    grp.sync_global_permissions()
    return grp


class UnitCategoryModelTests(AccessMatrixBase):
    def test_units_inherit_unless_overridden(self):
        ir = UnitCategory.objects.create(name="Incident Response", is_siloed=True, share_schedules=True)
        self.alpha.category = ir
        self.alpha.save()
        self.assertTrue(self.alpha.effective_is_siloed)
        self.assertTrue(self.alpha.effective_share_schedules)
        self.alpha.silo_mode = InheritMode.OFF
        self.assertFalse(self.alpha.effective_is_siloed)
        self.bravo.silo_mode = InheritMode.ON  # no category: its own setting
        self.assertTrue(self.bravo.effective_is_siloed)
        self.assertFalse(self.bravo.effective_share_schedules)

    def test_deleting_a_category_uncategorises_its_units(self):
        cat = UnitCategory.objects.create(name="Pentest")
        self.alpha.category = cat
        self.alpha.save()
        cat.delete()
        self.alpha.refresh_from_db()
        self.assertIsNone(self.alpha.category)

    def test_reserved_slug(self):
        self.assertNotEqual(UnitCategory.objects.create(name="Create").slug, "create")


class UnitCategoryPagesTests(AccessMatrixBase):
    def setUp(self):
        super().setUp()
        self.admin = User.objects.create_user(email="admin@test.com", password="pw12345")
        self.admin.groups.add(_global_group(GlobalRoles.ADMIN))
        self.admin = User.objects.get(pk=self.admin.pk)
        self.cat = UnitCategory.objects.create(name="Incident Response", is_siloed=True)

    def test_admin_manages_categories(self):
        c = self.http(self.admin)
        resp = c.post(reverse("unitcategory_create"), {"name": "Pentest", "order": 1, "description": ""})
        self.assertEqual(resp.status_code, 302)
        cat = UnitCategory.objects.get(name="Pentest")
        resp = c.post(reverse("unitcategory_update", kwargs={"slug": cat.slug}),
                      {"name": "Pentest", "order": 2, "description": "", "is_siloed": "on"})
        self.assertEqual(resp.status_code, 302)
        cat.refresh_from_db()
        self.assertTrue(cat.is_siloed)
        self.assertEqual(c.post(reverse("unitcategory_delete", kwargs={"slug": cat.slug})).status_code, 302)
        self.assertFalse(UnitCategory.objects.filter(pk=cat.pk).exists())

    def test_everyone_sees_categories_but_cant_change_them(self):
        c = self.http(self.a_consultant)
        self.assertEqual(c.get(reverse("unitcategory_detail", kwargs={"slug": self.cat.slug})).status_code, 200)
        self.assertEqual(c.get(reverse("unitcategory_create")).status_code, 403)
        self.assertEqual(c.get(reverse("unitcategory_update", kwargs={"slug": self.cat.slug})).status_code, 403)
        self.assertEqual(c.post(reverse("unitcategory_delete", kwargs={"slug": self.cat.slug})).status_code, 403)

    def test_unit_list_is_grouped(self):
        self.alpha.category = self.cat
        self.alpha.save()
        resp = self.http(self.a_consultant).get(reverse("organisationalunit_list"))
        groups = resp.context["unit_groups"]
        self.assertEqual(groups[0]["category"], self.cat)
        self.assertEqual(groups[0]["units"], [self.alpha])
        self.assertIsNone(groups[-1]["category"])
        self.assertIn(self.bravo, groups[-1]["units"])

    def test_a_lead_with_no_site_role_reaches_their_own_unit(self):
        lead = User.objects.create_user(email="lead@test.com", password="pw12345")
        OrganisationalUnitMember.objects.create(unit=self.alpha, member=lead)
        self.alpha.leads.add(lead)  # leads get the Manager role
        lead = User.objects.get(pk=lead.pk)
        self.assertFalse(lead.groups.exists())
        c = self.http(lead)
        resp = c.get(reverse("organisationalunit_list"))
        self.assertEqual(resp.status_code, 200)
        units = [u for g in resp.context["unit_groups"] for u in g["units"]]
        self.assertEqual(units, [self.alpha])
        home = c.get(reverse("home"), follow=True)
        self.assertContains(home, reverse("organisationalunit_list"))
        self.assertContains(home, reverse("job_list"))
        resp = c.get(reverse("job_list"))
        self.assertEqual(resp.status_code, 200)
        self.assertIn(self.job_a, resp.context["object_list"])
        self.assertNotIn(self.job_b, resp.context["object_list"])
        self.assertEqual(c.get(self.alpha.get_absolute_url()).status_code, 200)
        self.assertEqual(c.get(self.bravo.get_absolute_url()).status_code, 403)

    def test_no_unit_no_unit_list(self):
        nobody = User.objects.create_user(email="nobody@test.com", password="pw12345")
        self.assertEqual(self.http(nobody).get(reverse("organisationalunit_list")).status_code, 403)
        self.assertEqual(self.http(nobody).get(reverse("job_list")).status_code, 403)

    def test_only_category_managers_change_a_units_visibility(self):
        manager = User.objects.get(pk=self.a_consultant.pk)
        OrganisationalUnitMember.objects.get(unit=self.alpha, member=manager).roles.add(_role("Manager"))
        manager = User.objects.get(pk=manager.pk)
        form = OrganisationalUnitForm(instance=self.alpha, user=manager)
        for name in OrganisationalUnitForm.VISIBILITY_FIELDS:
            self.assertTrue(form.fields[name].disabled, name)
        form = OrganisationalUnitForm(instance=self.alpha, user=self.admin)
        self.assertFalse(form.fields["silo_mode"].disabled)

    def test_api(self):
        self.alpha.category = self.cat
        self.alpha.save()
        c = self.http(self.a_consultant)
        data = json.loads(c.get("/api/v1/unit-categories/").content)
        self.assertEqual([r["name"] for r in data["results"]], ["Incident Response"])
        self.assertTrue(data["results"][0]["is_siloed"])
        unit = json.loads(c.get("/api/v1/org-units/{}/".format(self.alpha.pk)).content)
        self.assertEqual(unit["category"]["id"], self.cat.pk)
        self.assertTrue(unit["is_siloed"])


class SiloAccessGrantTests(AccessMatrixBase):
    def setUp(self):
        super().setUp()
        self.admin = User.objects.create_user(email="admin@test.com", password="pw12345")
        self.admin.groups.add(_global_group(GlobalRoles.ADMIN))
        self.admin = User.objects.get(pk=self.admin.pk)
        self.url = reverse("user_silo_access", kwargs={"email": self.a_consultant.email})

    def test_no_role_carries_it(self):
        for role, perms in GlobalRoles.PERMISSIONS:
            self.assertNotIn("jobtracker.view_all_silos", perms)
        from chaotica_utils.enums import UnitRoles

        for role, perms in UnitRoles.PERMISSIONS:
            self.assertNotIn("jobtracker.view_all_silos", perms)

    def test_user_managers_without_it_cant_grant_it(self):
        self.assertEqual(self.http(self.admin).post(self.url, {"grant": "1"}).status_code, 403)
        self.assertEqual(self.http(self.a_consultant).get(self.url).status_code, 403)

    def test_grant_and_revoke_are_audited(self):
        root = User.objects.get(pk=self.root.pk)
        c = self.http(root)
        self.assertEqual(c.post(self.url, {"grant": ["0", "1"]}).status_code, 200)
        self.assertTrue(User.objects.get(pk=self.a_consultant.pk).has_perm("jobtracker.view_all_silos"))
        # A holder who manages users may pass it on.
        self.admin.user_permissions.add(Permission.objects.get(codename="view_all_silos"))
        c2 = self.http(User.objects.get(pk=self.admin.pk))
        self.assertEqual(c2.post(self.url, {"grant": "0"}).status_code, 200)
        self.assertFalse(User.objects.get(pk=self.a_consultant.pk).has_perm("jobtracker.view_all_silos"))
        self.assertEqual(
            AuditEvent.objects.filter(message__icontains="access to all silos").count(), 2
        )


class RestrictedClientFieldTests(AccessMatrixBase):
    def _data(self, restricted):
        data = {"name": self.client_obj.name, "short_name": "", "specific_requirements": "",
                "specific_reporting_requirements": "", "account_managers": [self.root.pk]}
        if restricted:
            data["is_restricted"] = "on"
        return data

    def test_anyone_editing_can_restrict_but_only_admins_lift_it(self):
        editor = User.objects.get(pk=self.a_consultant.pk)
        form = ClientForm(self._data(True), instance=self.client_obj, user=editor)
        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        self.client_obj.refresh_from_db()
        self.assertTrue(self.client_obj.is_restricted)
        form = ClientForm(self._data(False), instance=self.client_obj, user=editor)
        self.assertTrue(form.fields["is_restricted"].disabled)
        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        self.client_obj.refresh_from_db()
        self.assertTrue(self.client_obj.is_restricted)
        root = User.objects.get(pk=self.root.pk)
        form = ClientForm(self._data(False), instance=self.client_obj, user=root)
        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        self.client_obj.refresh_from_db()
        self.assertFalse(self.client_obj.is_restricted)


class CommentAuthorshipTests(AccessMatrixBase):
    def test_comment_records_author_and_unit(self):
        c = self.http(self.a_scheduler)
        start = self.start + timedelta(days=2)
        params = "?resource_id={}".format(self.a_consultant.pk)
        resp = c.post(
            reverse("create_scheduler_comment") + params,
            {"user": self.a_consultant.pk, "comment": "Hold for client call",
             "start": start.strftime("%Y-%m-%d %H:%M:%S"),
             "end": (start + timedelta(hours=2)).strftime("%Y-%m-%d %H:%M:%S")},
        )
        self.assertEqual(resp.status_code, 200, resp.content[:300])
        comment = TimeSlotComment.objects.get(comment="Hold for client call")
        self.assertEqual(comment.created_by, self.a_scheduler)
        self.assertEqual(comment.unit, self.alpha)
