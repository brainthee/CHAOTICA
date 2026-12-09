"""Phase 4 of docs/planning/unit_silos.md: the silo policy (jobtracker.silo)
and policy.explain, before they're wired into any page.

Cast (AccessMatrixBase): Alpha is open; Bravo goes in the siloed category
"Incident Response". borrowed (Alpha) is a guest on Bravo's job."""

from datetime import timedelta

from constance.test import override_config
from django.contrib.auth.models import Permission

from chaotica_utils.models import User
from jobtracker.enums import DefaultTimeSlotTypes
from jobtracker.job_visibility import can_view_job
from jobtracker.models import (
    InheritMode,
    OrganisationalUnit,
    OrganisationalUnitMember,
    Project,
    TimeSlot,
    TimeSlotComment,
    TimeSlotType,
    UnitCategory,
)
from jobtracker.policy import PolicyContext
from jobtracker.silo import OPEN, SiloViewer, unit_silo_key, user_silo_keys

from .test_access_matrix import AccessMatrixBase, _role

ON = override_config(UNIT_SILOS_ENABLED=True)


class SiloBase(AccessMatrixBase):
    def setUp(self):
        super().setUp()
        self.ir = UnitCategory.objects.create(name="Incident Response", is_siloed=True)
        self.bravo.category = self.ir
        self.bravo.save()
        self.ir_key = "category:{}".format(self.ir.pk)

    def viewer(self, user, enabled=True):
        return SiloViewer(User.objects.get(pk=user.pk), enabled=enabled)

    def grant_all_silos(self, user):
        user.user_permissions.add(Permission.objects.get(codename="view_all_silos"))


class SiloKeyTests(SiloBase):
    def test_unit_keys(self):
        self.assertEqual(unit_silo_key(self.alpha), OPEN)
        self.assertEqual(unit_silo_key(self.bravo), self.ir_key)
        self.bravo.silo_mode = InheritMode.OFF
        self.assertEqual(unit_silo_key(self.bravo), OPEN)
        self.alpha.silo_mode = InheritMode.ON  # siloed on its own
        self.assertEqual(unit_silo_key(self.alpha), "unit:{}".format(self.alpha.pk))
        self.assertEqual(unit_silo_key(None), OPEN)

    def test_viewer_keys(self):
        self.assertEqual(user_silo_keys(self.a_consultant), {OPEN})
        self.assertEqual(user_silo_keys(self.b_consultant), {self.ir_key})
        nobody = User.objects.create_user(email="nobody@test.com", password="pw12345")
        self.assertEqual(user_silo_keys(nobody), {OPEN})

    def test_people_in_two_units_hold_both_keys(self):
        OrganisationalUnitMember.objects.create(unit=self.bravo, member=self.a_consultant)
        self.assertEqual(user_silo_keys(self.a_consultant), {OPEN, self.ir_key})

    def test_leavers_dont_keep_the_key(self):
        m = OrganisationalUnitMember.objects.get(unit=self.bravo, member=self.b_consultant)
        m.left_date = self.start
        m.save()
        self.assertEqual(user_silo_keys(self.b_consultant), {OPEN})


class WorkDetailTests(SiloBase):
    def test_flag_off_changes_nothing(self):
        v = self.viewer(self.a_consultant, enabled=False)
        self.assertTrue(v.work_ok(self.b_slot))
        self.client_obj.is_restricted = True
        self.client_obj.save()
        self.assertTrue(v.work_ok(TimeSlot.objects.get(pk=self.b_slot.pk)))

    def test_open_viewers_dont_see_siloed_work(self):
        self.assertFalse(self.viewer(self.a_consultant).work_ok(self.b_slot))
        self.assertTrue(self.viewer(self.a_consultant).work_ok(self.a_slot))

    def test_silos_are_two_way(self):
        self.assertFalse(self.viewer(self.b_consultant).work_ok(self.a_slot))
        self.assertTrue(self.viewer(self.b_consultant).work_ok(self.b_slot))

    def test_a_guests_booking_is_keyed_by_the_job(self):
        # borrowed (Alpha, open) is booked on Bravo's siloed job.
        self.assertTrue(self.viewer(self.b_consultant).work_ok(self.borrowed_slot))
        self.assertFalse(self.viewer(self.a_scheduler).work_ok(self.borrowed_slot))
        self.assertTrue(self.viewer(self.borrowed).work_ok(self.borrowed_slot))  # own

    def test_multi_unit_people_see_both(self):
        OrganisationalUnitMember.objects.create(unit=self.bravo, member=self.a_consultant)
        v = self.viewer(self.a_consultant)
        self.assertTrue(v.work_ok(self.a_slot))
        self.assertTrue(v.work_ok(self.b_slot))

    def test_all_silos_and_superusers(self):
        self.grant_all_silos(self.a_consultant)
        self.assertTrue(self.viewer(self.a_consultant).work_ok(self.b_slot))
        self.assertTrue(self.viewer(self.root).work_ok(self.b_slot))

    def test_restricted_client_needs_the_job_gate(self):
        self.client_obj.is_restricted = True
        self.client_obj.save()
        slot = TimeSlot.objects.get(pk=self.b_other_slot.pk)
        # Not even the silo's own members, nor all-silos holders...
        b_colleague = User.objects.create_user(email="b2@test.com", password="pw12345")
        OrganisationalUnitMember.objects.create(unit=self.bravo, member=b_colleague)
        self.assertFalse(self.viewer(b_colleague).work_ok(slot))
        self.grant_all_silos(self.a_consultant)
        self.assertFalse(self.viewer(self.a_consultant).work_ok(slot))
        # ...only superusers (and the job gate, applied by the caller).
        self.assertTrue(self.viewer(self.root).work_ok(slot))

    def test_person_level_time_isnt_siloed(self):
        internal = TimeSlot.objects.create(
            user=self.b_consultant,
            slot_type=TimeSlotType.get_builtin_object(DefaultTimeSlotTypes.INTERNAL_PROJECT),
            start=self.start + timedelta(days=3), end=self.end + timedelta(days=3),
        )
        self.assertTrue(self.viewer(self.a_consultant).work_ok(internal))

    def test_project_bookings_are_keyed_by_the_projects_unit(self):
        project = Project.objects.create(title="IR retainer", unit=self.bravo, created_by=self.root)
        slot = TimeSlot.objects.create(
            user=self.b_consultant, project=project,
            slot_type=TimeSlotType.get_builtin_object(DefaultTimeSlotTypes.INTERNAL_PROJECT),
            start=self.start + timedelta(days=4), end=self.end + timedelta(days=4),
        )
        self.assertFalse(self.viewer(self.a_consultant).work_ok(slot))
        self.assertTrue(self.viewer(self.b_consultant).work_ok(slot))


class CommentTests(SiloBase):
    def comment(self, person, unit=None, author=None):
        return TimeSlotComment.objects.create(
            user=person, unit=unit, created_by=author, comment="note",
            start=self.start, end=self.end,
        )

    def test_comment_follows_its_unit(self):
        c = self.comment(self.borrowed, unit=self.bravo, author=self.b_consultant)
        self.assertFalse(self.viewer(self.a_scheduler).comment_ok(c))
        self.assertTrue(self.viewer(self.b_consultant).comment_ok(c))
        self.assertTrue(self.viewer(self.borrowed).comment_ok(c))  # their own schedule
        c2 = self.comment(self.borrowed, unit=self.alpha, author=self.a_scheduler)
        self.assertTrue(self.viewer(self.a_consultant).comment_ok(c2))
        self.assertFalse(self.viewer(self.b_consultant).comment_ok(c2))

    def test_legacy_comments_take_the_persons_silo(self):
        c = self.comment(self.b_consultant)
        self.assertFalse(self.viewer(self.a_scheduler).comment_ok(c))
        c = self.comment(self.a_consultant)
        self.assertTrue(self.viewer(self.a_scheduler).comment_ok(c))

    def test_flag_off(self):
        c = self.comment(self.b_consultant)
        self.assertTrue(self.viewer(self.a_scheduler, enabled=False).comment_ok(c))


class ExplainTests(SiloBase):
    def rows(self, obj):
        return {r["user"].pk: r for r in PolicyContext(self.root).explain(obj)}

    def test_job_access_matches_the_job_rule(self):
        for job in (self.job_a, self.job_b, self.job_b2):
            rows = self.rows(job)
            listed = {pk for pk, r in rows.items() if r["job_access"]}
            allowed = {u.pk for u in User.objects.filter(is_active=True) if can_view_job(u, job)}
            self.assertEqual(listed, allowed, job)

    def test_reasons(self):
        rows = self.rows(self.job_b)
        self.assertIn("Superuser", rows[self.root.pk]["job_access"])
        self.assertIn("Consultant in Bravo", rows[self.b_consultant.pk]["job_access"])
        self.assertTrue(any(r.startswith("Guest (booked on phase") for r in rows[self.borrowed.pk]["job_access"]))
        # Alpha's consultants can't open it, but see borrowed's schedule.
        self.assertEqual(rows[self.a_consultant.pk]["job_access"], [])
        self.assertTrue(rows[self.a_consultant.pk]["booking_details"])

    def test_booking_details_follow_the_silo(self):
        # Alpha's scheduler sees borrowed's schedule, so sees what their
        # booking on Bravo's job is - until the silo is on.
        with override_config(UNIT_SILOS_ENABLED=False):
            rows = self.rows(self.job_b)
            self.assertTrue(rows[self.a_scheduler.pk]["booking_details"])
            self.assertFalse(rows[self.a_scheduler.pk]["job_access"])
        with ON:
            rows = self.rows(self.job_b)
            self.assertNotIn(self.a_scheduler.pk, rows)
