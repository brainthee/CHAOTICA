"""Phase 3 of docs/planning/unit_silos.md: unit categories, per-user
view_all_silos, Client.is_restricted and comment authorship (no enforcement
yet - that's Phases 5 and 7)."""

import json
from django.conf import settings
from django.urls import reverse

from chaotica_utils.enums import GlobalRoles
from chaotica_utils.models import Group, User
from jobtracker.forms import OrganisationalUnitForm
from jobtracker.models import InheritMode, OrganisationalUnitMember, UnitCategory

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
