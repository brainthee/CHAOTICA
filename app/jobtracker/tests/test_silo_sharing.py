"""Phase 6 of docs/planning/unit_silos.md: a category's share_schedules lets
schedule viewers in one of its units see all its (sharing) units' people."""

from constance.test import override_config

from chaotica_utils.models import User
from jobtracker.models import InheritMode, OrganisationalUnit, OrganisationalUnitMember, UnitCategory
from jobtracker.policy import PolicyContext
from jobtracker.utils import viewable_schedule_user_pks

from .test_access_matrix import AccessMatrixBase

ON = override_config(UNIT_SILOS_ENABLED=True)


class ShareSchedulesTests(AccessMatrixBase):
    def setUp(self):
        super().setUp()
        self.ir = UnitCategory.objects.create(
            name="Incident Response", is_siloed=True, share_schedules=True
        )
        self.bravo.category = self.ir
        self.bravo.save()
        self.charlie = OrganisationalUnit.objects.create(name="Charlie", category=self.ir)
        self.c_person = User.objects.create_user(email="c.person@test.com", password="pw12345")
        OrganisationalUnitMember.objects.create(unit=self.charlie, member=self.c_person)

    def seen(self, user):
        return viewable_schedule_user_pks(User.objects.get(pk=user.pk))

    def test_off_by_default(self):
        self.assertNotIn(self.c_person.pk, self.seen(self.b_consultant))

    def test_sharing_units_see_each_other(self):
        with ON:
            self.assertIn(self.c_person.pk, self.seen(self.b_consultant))
            # ...but only the category's units, and only for schedule viewers.
            self.assertNotIn(self.c_person.pk, self.seen(self.a_consultant))
            self.assertNotIn(self.a_consultant.pk, self.seen(self.b_consultant))
            self.assertNotIn(self.b_consultant.pk, self.seen(self.c_person))

    def test_a_unit_can_opt_out(self):
        self.charlie.share_schedules_mode = InheritMode.OFF
        self.charlie.save()
        with ON:
            self.assertNotIn(self.c_person.pk, self.seen(self.b_consultant))

    def test_a_unit_can_opt_in_when_the_category_doesnt(self):
        self.ir.share_schedules = False
        self.ir.save()
        with ON:
            self.assertNotIn(self.c_person.pk, self.seen(self.b_consultant))
            for unit in (self.bravo, self.charlie):
                unit.share_schedules_mode = InheritMode.ON
                unit.save()
            self.assertIn(self.c_person.pk, self.seen(self.b_consultant))

    def test_explain_names_the_sharing(self):
        from .test_access_matrix import _role

        OrganisationalUnitMember.objects.get(unit=self.charlie, member=self.c_person).roles.add(
            _role("Consultant")
        )
        with ON:
            rows = {r["user"].pk: r for r in PolicyContext(self.root).explain(self.job_b)}
            row = rows[self.c_person.pk]
            self.assertEqual(row["job_access"], [])
            self.assertTrue(any("shared across the category" in r for r in row["booking_details"]))
