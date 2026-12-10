"""Fixes from the full review of the unit silos branch (docs/planning/unit_silos.md)."""

from datetime import timedelta

from jobtracker.models import TimeSlotComment

from .test_access_matrix import AccessMatrixBase


class ClearRangeCommentTests(AccessMatrixBase):
    def test_splitting_a_comment_keeps_its_author_and_unit(self):
        TimeSlotComment.objects.create(
            user=self.a_consultant, start=self.start, end=self.end + timedelta(days=4),
            comment="Away at a conference", created_by=self.a_scheduler, unit=self.alpha,
        )
        middle = (self.start + timedelta(days=2)).date()
        affected, created = self.a_consultant.clear_timeslot_comments_in_range(middle, middle)
        self.assertEqual(len(affected), 1)
        self.assertEqual(len(created), 2)
        for piece in created:
            self.assertEqual(piece.created_by, self.a_scheduler)
            self.assertEqual(piece.unit, self.alpha)
            self.assertEqual(piece.comment, "Away at a conference")
        self.assertEqual(TimeSlotComment.objects.filter(user=self.a_consultant).count(), 2)


class GuestWholeJobTests(AccessMatrixBase):
    """A guest with a role on one phase doesn't get the job-wide actions (D13)."""

    def setUp(self):
        super().setUp()
        from jobtracker.enums import PhaseStatuses
        from jobtracker.models import Phase

        self.phase_b3 = Phase.objects.create(
            job=self.job_b, title="Bravo Third Phase", status=PhaseStatuses.SCHEDULED_CONFIRMED
        )
        self.phase_b.report_author = self.borrowed
        self.phase_b.save()

    def test_job_wide_actions(self):
        from constance.test import override_config
        from django.urls import reverse

        from jobtracker.enums import JobGuestPermissions

        perm = ["jobtracker.can_update_job"]
        with override_config(UNIT_SILOS_ENABLED=True):
            self.assertFalse(JobGuestPermissions.permits(self.borrowed, self.job_b, perm))
            self.assertTrue(JobGuestPermissions.permits(self.borrowed, self.job_b, perm, phase=self.phase_b))
            c = self.http(self.borrowed)
            self.assertEqual(c.post(reverse("job_clone", kwargs={"slug": self.job_b.slug})).status_code, 403)
            self.assertEqual(c.get(reverse("phases_bulk_qa_modal", kwargs={"job_slug": self.job_b.slug})).status_code, 403)
            resp = c.get(reverse("job_detail", kwargs={"slug": self.job_b.slug}))
            self.assertFalse(resp.context["can_update_job"])
            self.assertNotContains(resp, "Bulk Assign QA")
        with override_config(UNIT_SILOS_ENABLED=False):
            self.assertTrue(JobGuestPermissions.permits(self.borrowed, self.job_b, perm))


class BillingCodeEditScopeTests(AccessMatrixBase):
    def test_edit_and_delete_follow_the_detail_page(self):
        from django.conf import settings
        from django.urls import reverse

        from chaotica_utils.enums import GlobalRoles
        from chaotica_utils.models import Group, User
        from jobtracker.models import BillingCode, Client

        grp = Group.objects.get(name=settings.GLOBAL_GROUP_PREFIX + dict(GlobalRoles.CHOICES)[GlobalRoles.DELIVERY_MGR])
        grp.sync_global_permissions()
        manager = User.objects.create_user(email="gm@test.com", password="pw12345")
        manager.groups.add(grp)
        manager = User.objects.get(pk=manager.pk)
        self.assertTrue(manager.has_perm("jobtracker.change_billingcode"))
        hidden = BillingCode.objects.create(code="ELSEWHERE-1", client=Client.objects.create(name="Nobody's Client"))
        c = self.http(manager)
        for name in ("billingcode_detail", "billingcode_update", "billingcode_delete"):
            self.assertEqual(c.get(reverse(name, kwargs={"code": hidden.code})).status_code, 404, name)
        self.assertEqual(c.post(reverse("billingcode_delete", kwargs={"code": hidden.code})).status_code, 404)
        self.assertTrue(BillingCode.objects.filter(pk=hidden.pk).exists())


class OtherSiloCommentTests(AccessMatrixBase):
    """borrowed (Alpha) is also in siloed Bravo; Bravo wrote a comment on them."""

    def setUp(self):
        super().setUp()
        from jobtracker.models import OrganisationalUnitMember, UnitCategory

        from .test_access_matrix import _role

        cat = UnitCategory.objects.create(name="IR", is_siloed=True)
        self.bravo.category = cat
        self.bravo.save()
        m = OrganisationalUnitMember.objects.create(unit=self.bravo, member=self.borrowed)
        m.roles.add(_role("Consultant"))
        self.note = TimeSlotComment.objects.create(
            user=self.borrowed, start=self.start, end=self.end,
            comment="Bravo incident bridge", created_by=self.b_consultant, unit=self.bravo,
        )

    def _clear_url(self):
        from django.urls import reverse

        return reverse("clear_scheduler_range") + "?start={}&end={}&resource_id={}".format(
            self.start.strftime("%Y-%m-%d"), self.end.strftime("%Y-%m-%d"), self.borrowed.pk,
        )

    def test_not_reachable_by_pk(self):
        from constance.test import override_config
        from django.urls import reverse

        c = self.http(self.a_scheduler)
        with override_config(UNIT_SILOS_ENABLED=True):
            for name in ("change_scheduler_slot_comment", "change_scheduler_slot_comment_date",
                         "delete_scheduler_slot_comment"):
                self.assertEqual(c.get(reverse(name, kwargs={"pk": self.note.pk})).status_code, 403, name)
        with override_config(UNIT_SILOS_ENABLED=False):
            url = reverse("change_scheduler_slot_comment", kwargs={"pk": self.note.pk})
            self.assertEqual(c.get(url).status_code, 200)

    def test_clear_range_neither_shows_nor_clears_it(self):
        from constance.test import override_config

        c = self.http(self.a_scheduler)
        with override_config(UNIT_SILOS_ENABLED=True):
            preview = c.get(self._clear_url()).json()["html_form"]
            self.assertNotIn("Bravo incident bridge", preview)
            self.assertIn("1 comment from another team will be kept", preview)
            self.assertTrue(c.post(self._clear_url(), {"user_action": "approve_action"}).json()["form_is_valid"])
        self.assertTrue(TimeSlotComment.objects.filter(pk=self.note.pk).exists())


class RestrictedProjectBookingTests(AccessMatrixBase):
    def test_project_bookings_follow_client_involvement(self):
        from constance.test import override_config

        from chaotica_utils.models import User
        from jobtracker.enums import DefaultTimeSlotTypes
        from jobtracker.models import Client, Project, TimeSlot, TimeSlotType
        from jobtracker.utils import SlotDetailVisibility

        secret = Client.objects.create(name="Hush Ltd", is_restricted=True)
        project = Project.objects.create(title="Hush retainer", client=secret, unit=self.alpha, created_by=self.root)
        slot = TimeSlot.objects.create(
            user=self.a_consultant, project=project,
            slot_type=TimeSlotType.get_builtin_object(DefaultTimeSlotTypes.INTERNAL_PROJECT),
            start=self.start + timedelta(days=3), end=self.end + timedelta(days=3),
        )
        with override_config(UNIT_SILOS_ENABLED=True):
            colleague = SlotDetailVisibility(User.objects.get(pk=self.a_scheduler.pk))
            self.assertFalse(colleague.sees_work_ids(self.a_consultant.pk, project_id=project.pk))
            self.assertFalse(colleague.sees(slot))
            secret.account_managers.add(self.a_scheduler)
            involved = SlotDetailVisibility(User.objects.get(pk=self.a_scheduler.pk))
            self.assertTrue(involved.sees_work_ids(self.a_consultant.pk, project_id=project.pk))
            self.assertTrue(involved.sees(slot))

    def test_deleted_phase_in_history_is_busy(self):
        from constance.test import override_config

        from chaotica_utils.models import User
        from jobtracker.utils import SlotDetailVisibility

        with override_config(UNIT_SILOS_ENABLED=True):
            vis = SlotDetailVisibility(User.objects.get(pk=self.a_scheduler.pk))
            self.assertFalse(vis.sees_ids(self.a_consultant.pk, phase_id=987654))
        with override_config(UNIT_SILOS_ENABLED=False):
            vis = SlotDetailVisibility(User.objects.get(pk=self.a_scheduler.pk))
            self.assertTrue(vis.sees_ids(self.a_consultant.pk, phase_id=987654))


class FilterDoesntRevealBusyTests(AccessMatrixBase):
    def test_client_filter(self):
        from django.conf import settings

        from chaotica_utils.enums import GlobalRoles
        from chaotica_utils.models import Group, User

        grp = Group.objects.get(name=settings.GLOBAL_GROUP_PREFIX + dict(GlobalRoles.CHOICES)[GlobalRoles.DELIVERY_MGR])
        grp.sync_global_permissions()
        manager = User.objects.create_user(email="gm2@test.com", password="pw12345")
        manager.groups.add(grp)
        manager = User.objects.get(pk=manager.pk)
        from constance.test import override_config

        from jobtracker.models import UnitCategory

        self.bravo.category = UnitCategory.objects.create(name="IR", is_siloed=True)
        self.bravo.save()
        params = dict(self.window(), clients=self.client_obj.pk)
        with override_config(UNIT_SILOS_ENABLED=True):
            data = self.http(manager).get("/api/v1/schedule/", params).json()
        people = {u["user"] for u in data["users"]}
        # Bravo's people are on the client's work only in Bravo's jobs, in a
        # silo the manager isn't in: the filter doesn't name them.
        self.assertNotIn(self.b_consultant.pk, people)
        for row in data["timeslots"]:
            if row.get("redacted"):
                self.assertTrue(row["out_of_scope"], row)


class SiloedProjectTests(AccessMatrixBase):
    def test_other_silos_projects(self):
        from constance.test import override_config
        from django.urls import reverse

        from jobtracker.models import Project, UnitCategory
        from jobtracker.policy import PolicyContext

        self.bravo.category = UnitCategory.objects.create(name="IR", is_siloed=True)
        self.bravo.save()
        project = Project.objects.create(title="Bravo retainer", unit=self.bravo, created_by=self.root)
        mine = Project.objects.create(title="Alpha retainer", unit=self.alpha, created_by=self.root)
        with override_config(UNIT_SILOS_ENABLED=True):
            seen = set(PolicyContext(self.a_consultant).scope("project.view", Project.objects.all()))
            if mine in seen:  # the viewer has the global view_project
                self.assertNotIn(project, seen)
                c = self.http(self.a_consultant)
                self.assertNotContains(c.get(reverse("project_list")), "Bravo retainer")
                self.assertEqual(c.get(reverse("project_detail", kwargs={"slug": project.slug})).status_code, 404)
                bravo_seen = set(PolicyContext(self.b_consultant).scope("project.view", Project.objects.all()))
                self.assertIn(project, bravo_seen)
            else:
                self.skipTest("the cast's site role doesn't hold view_project")
        with override_config(UNIT_SILOS_ENABLED=False):
            if mine in set(PolicyContext(self.a_consultant).scope("project.view", Project.objects.all())):
                self.assertIn(project, set(PolicyContext(self.a_consultant).scope("project.view", Project.objects.all())))


class SocketRebuildTests(AccessMatrixBase):
    """A board's visibility rebuild re-reads the user and re-checks the scope."""

    def _consumer(self, user, **route):
        from jobtracker.consumers import ScheduleConsumer

        consumer = ScheduleConsumer()
        consumer.scope = {"user": user, "url_route": {"kwargs": route}}
        return consumer

    def test_losing_the_job_closes_the_board(self):
        consumer = self._consumer(self.borrowed, job_id=self.job_b.pk)
        self.assertEqual(
            consumer._authorise(self.borrowed), "schedule_job_{}".format(self.job_b.pk)
        )
        self.assertTrue(hasattr(consumer, "_vis_built"))
        self.assertTrue(consumer.refresh())
        self.borrowed_slot.delete()  # no longer on job B's team
        self.assertFalse(consumer.refresh())

    def test_rebuild_sees_a_new_grant(self):
        from django.contrib.auth.models import Permission

        user = self.a_consultant
        consumer = self._consumer(user)
        consumer._authorise(user)
        self.assertFalse(user.has_perm("jobtracker.view_all_silos"))  # caches perms
        user.user_permissions.add(Permission.objects.get(codename="view_all_silos"))
        self.assertTrue(consumer.refresh())
        self.assertTrue(consumer.scope["user"].has_perm("jobtracker.view_all_silos"))


class LeadRoleTests(AccessMatrixBase):
    def test_removing_a_lead_keeps_a_manager_role_given_deliberately(self):
        from jobtracker.models import OrganisationalUnitMember

        from .test_access_matrix import _role

        manager = _role("Manager")
        m = OrganisationalUnitMember.objects.get(unit=self.alpha, member=self.a_scheduler)
        m.roles.add(manager)  # given on purpose
        self.alpha.leads.add(self.a_scheduler)
        self.alpha.leads.remove(self.a_scheduler)
        self.assertTrue(m.roles.filter(pk=manager.pk).exists())

    def test_removing_a_lead_drops_the_role_leading_gave(self):
        from jobtracker.models import OrganisationalUnitMember

        from .test_access_matrix import _role

        manager = _role("Manager")
        self.alpha.leads.add(self.a_consultant)
        m = OrganisationalUnitMember.objects.get(unit=self.alpha, member=self.a_consultant)
        self.assertTrue(m.roles.filter(pk=manager.pk).exists())
        self.alpha.leads.remove(self.a_consultant)
        self.assertFalse(m.roles.filter(pk=manager.pk).exists())


class CommentFilterAgreesTests(OtherSiloCommentTests):
    def test_sql_filter_matches_the_rule(self):
        from constance.test import override_config

        from chaotica_utils.models import User
        from jobtracker.silo import SiloViewer, comment_q

        TimeSlotComment.objects.create(user=self.borrowed, start=self.start, end=self.end, comment="legacy")
        TimeSlotComment.objects.create(user=self.b_consultant, start=self.start, end=self.end, comment="legacy b")
        TimeSlotComment.objects.create(
            user=self.a_consultant, start=self.start, end=self.end, comment="alpha", unit=self.alpha,
        )
        with override_config(UNIT_SILOS_ENABLED=True):
            for viewer in (self.a_scheduler, self.b_consultant, self.borrowed):
                viewer = User.objects.get(pk=viewer.pk)
                silo = SiloViewer(viewer)
                expected = {c.pk for c in TimeSlotComment.objects.all() if silo.comment_ok(c)}
                got = set(TimeSlotComment.objects.filter(comment_q(viewer)).values_list("pk", flat=True))
                self.assertEqual(got, expected, viewer.email)
            self.assertNotIn(
                self.note.pk,
                set(TimeSlotComment.objects.filter(comment_q(self.a_scheduler)).values_list("pk", flat=True)),
            )


class RestrictingLocksNobodyOutTests(AccessMatrixBase):
    def test_restricting_needs_you_on_it(self):
        from constance.test import override_config

        from chaotica_utils.models import User
        from jobtracker.forms import ClientForm
        from jobtracker.models import Client

        lonely = Client.objects.create(name="Lonely Ltd")
        editor = User.objects.get(pk=self.b_consultant.pk)
        data = {"name": "Lonely Ltd", "short_name": "", "specific_requirements": "",
                "specific_reporting_requirements": "", "account_managers": [self.root.pk],
                "is_restricted": "on"}
        with override_config(UNIT_SILOS_ENABLED=True):
            form = ClientForm(data, instance=lonely, user=editor)
            self.assertFalse(form.is_valid())
            self.assertIn("is_restricted", form.errors)
            data["account_managers"] = [self.root.pk, editor.pk]
            self.assertTrue(ClientForm(data, instance=lonely, user=editor).is_valid())


class OwnClientStaysPickableTests(AccessMatrixBase):
    def test_a_records_own_client_stays_valid(self):
        from constance.test import override_config
        from django import forms

        from chaotica_utils.models import User
        from jobtracker.forms import limit_client_choices
        from jobtracker.models import Client, Job

        secret = Client.objects.create(name="Quiet Ltd", is_restricted=True)
        job = Job.objects.create(unit=self.bravo, client=secret, title="Quiet job", created_by=self.root, account_manager=self.root)

        class JobClientForm(forms.ModelForm):
            class Meta:
                model = Job
                fields = ["client"]

        viewer = User.objects.get(pk=self.a_consultant.pk)
        with override_config(UNIT_SILOS_ENABLED=True):
            form = JobClientForm(instance=job)
            limit_client_choices(form, user=viewer)
            self.assertIn(secret, form.fields["client"].queryset)
            form = JobClientForm()
            limit_client_choices(form, user=viewer)
            self.assertNotIn(secret, form.fields["client"].queryset)


class TimeslotFilterTests(AccessMatrixBase):
    def test_detail_filters_dont_match_busy_bookings(self):
        from constance.test import override_config

        from jobtracker.models import UnitCategory

        self.bravo.category = UnitCategory.objects.create(name="IR", is_siloed=True)
        self.bravo.save()
        c = self.http(self.a_scheduler)
        ids = lambda resp: {r["id"] for r in resp.json()["results"]}
        with override_config(UNIT_SILOS_ENABLED=True):
            rows = c.get("/api/v1/timeslots/").json()["results"]
            busy = {r["id"] for r in rows if r.get("redacted")}
            self.assertIn(self.borrowed_slot.pk, busy)
            self.assertNotIn(self.borrowed_slot.pk, ids(c.get("/api/v1/timeslots/", {"phase": self.phase_b.pk})))
            self.assertIn(self.a_slot.pk, ids(c.get("/api/v1/timeslots/", {"phase": self.phase_a.pk})))
