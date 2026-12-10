"""Leave reaches the right approver; managers stay current (T-07)."""

from datetime import timedelta

from constance.test import override_config
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client as TestHttpClient, TestCase
from django.urls import reverse
from django.utils import timezone
from guardian.shortcuts import assign_perm

from chaotica_utils.enums import LeaveRequestTypes
from chaotica_utils.forms.common import EditProfileForm
from chaotica_utils.models import User
from chaotica_utils.models.audit import AuditEvent
from chaotica_utils.models.leave import LeaveRequest
from jobtracker.models import (
    OrganisationalUnit,
    OrganisationalUnitMember,
    OrganisationalUnitRole,
)
from notifications.criteria_registry import user_manager
from notifications.enums import NotificationTypes
from notifications.models import (
    DynamicRuleCriteria,
    NotificationSubscription,
    OrgUnitRoleCriteria,
    SubscriptionRule,
)


class _Base(TestCase):
    def setUp(self):
        # First user is auto-promoted to superuser; keep it out of the way.
        User.objects.create_user(email="root@route.com", password="pw")
        self.unit = OrganisationalUnit.objects.create(name="Route Unit")
        self.person = User.objects.create_user(email="person@route.com", password="pw")
        self.boss = User.objects.create_user(email="boss@route.com", password="pw")
        self.new_boss = User.objects.create_user(email="newboss@route.com", password="pw")
        self.approver = User.objects.create_user(email="sd@route.com", password="pw")
        OrganisationalUnitMember.objects.create(unit=self.unit, member=self.person)
        OrganisationalUnitMember.objects.create(unit=self.unit, member=self.approver)
        # After the membership saves (they resync unit perms from roles).
        assign_perm("jobtracker.can_approve_leave_requests", self.approver, self.unit)
        # The unit lead is who a manager-less request goes to.
        self.unit.leads.add(self.approver)

    def _leave(self, **kwargs):
        defaults = dict(
            user=User.objects.get(pk=self.person.pk),
            start_date=timezone.now() + timedelta(days=7),
            end_date=timezone.now() + timedelta(days=8),
            type_of_leave=LeaveRequestTypes.ANNUAL_LEAVE,
        )
        defaults.update(kwargs)
        return LeaveRequest.objects.create(**defaults)

    def _set(self, user, **fields):
        user = User.objects.get(pk=user.pk)
        for k, v in fields.items():
            setattr(user, k, v)
        user.save()
        return user


class ApproverRoutingTests(_Base):
    def test_acting_manager_only_is_notified(self):
        self._set(self.person, acting_manager=self.boss)
        leave = self._leave()
        self.assertEqual(list(user_manager(leave)), [self.boss])
        self.assertEqual(list(leave.get_approvers()), [self.boss])

    def test_manager_and_acting_both_returned_active_only(self):
        self._set(self.person, manager=self.boss, acting_manager=self.new_boss)
        self._set(self.new_boss, is_active=False)
        leave = self._leave()
        self.assertEqual(list(user_manager(leave)), [self.boss])

    def test_inactive_manager_falls_back_to_unit_approvers(self):
        self._set(self.person, manager=self.boss)
        self._set(self.boss, is_active=False)
        leave = LeaveRequest.objects.get(pk=self._leave().pk)
        self.assertEqual(list(leave.get_approvers()), [self.approver])
        self.assertEqual(list(user_manager(leave)), [self.approver])
        self.assertTrue(leave.can_user_auth(self.approver))
        self.assertFalse(leave.can_user_auth(leave.user))

    def test_no_manager_routes_to_unit_approvers_not_self(self):
        leave = self._leave()
        self.assertEqual(list(leave.get_approvers()), [self.approver])
        self.assertFalse(leave.can_user_auth(self.person))

    def test_former_unit_role_holders_not_notified(self):
        role = OrganisationalUnitRole.objects.create(name="Leave Approver Test")
        criteria = OrgUnitRoleCriteria(unit_role=role)
        former = User.objects.create_user(email="former@route.com", password="pw")
        ms = OrganisationalUnitMember.objects.create(unit=self.unit, member=former)
        ms.roles.add(role)
        current = OrganisationalUnitMember.objects.get(unit=self.unit, member=self.approver)
        current.roles.add(role)
        leave = self._leave()
        self.assertEqual(
            set(criteria.get_matching_users(leave)), {former, self.approver}
        )
        ms.left_date = timezone.now()
        ms.save()
        self.assertEqual(set(criteria.get_matching_users(leave)), {self.approver})


class NoManagerFallbackTests(_Base):
    """A manager-less request pings a small group, not every approver."""

    def setUp(self):
        super().setUp()
        self.unit.leads.clear()
        self.manager_role = OrganisationalUnitRole.objects.filter(manage_role=True).first()
        if self.manager_role is None:
            self.manager_role = OrganisationalUnitRole.objects.create(name="Manager", manage_role=True)
        # Being made lead in the base setUp also granted the management role.
        OrganisationalUnitMember.objects.get(unit=self.unit, member=self.approver).roles.clear()
        # Clearing roles resyncs unit perms (so the direct grant went too): give
        # the approve perm back, without any role.
        assign_perm("jobtracker.can_approve_leave_requests", self.approver, self.unit)
        self.unit_manager = User.objects.create_user(email="um@route.com", password="pw")
        ms = OrganisationalUnitMember.objects.create(unit=self.unit, member=self.unit_manager)
        ms.roles.add(self.manager_role)

    def test_lead_preferred(self):
        self.unit.leads.add(self.boss)
        self.assertEqual(list(self._leave().get_approvers()), [self.boss])

    def test_unit_manager_role_when_no_lead(self):
        # self.approver holds the approve perm but isn't a lead or Manager: not pinged.
        self.assertEqual(list(self._leave().get_approvers()), [self.unit_manager])
        self.assertTrue(self._leave(
            start_date=timezone.now() + timedelta(days=20),
            end_date=timezone.now() + timedelta(days=21),
        ).can_user_auth(self.approver))

    def test_requester_who_is_the_lead_is_skipped(self):
        self.unit.leads.add(self.person)
        self.assertEqual(list(self._leave().get_approvers()), [self.unit_manager])

    def test_configured_fallback_when_nobody_in_unit(self):
        OrganisationalUnitMember.objects.filter(member=self.unit_manager).update(
            left_date=timezone.now()
        )
        with override_config(LEAVE_FALLBACK_APPROVER="NewBoss@route.com"):
            self.assertEqual(list(self._leave().get_approvers()), [self.new_boss])
        with override_config(LEAVE_FALLBACK_APPROVER=""):
            self.assertEqual(list(self._leave().get_approvers()), [])

    def test_configured_fallback_can_decide_and_see_it(self):
        OrganisationalUnitMember.objects.filter(member=self.unit_manager).update(
            left_date=timezone.now()
        )
        leave = self._leave()
        with override_config(LEAVE_FALLBACK_APPROVER="newboss@route.com"):
            self.assertTrue(leave.can_user_auth(self.new_boss))
            http = TestHttpClient(HTTP_HOST="localhost")
            http.force_login(self.new_boss)
            resp = http.get(reverse("manage_leave"))
            self.assertIn(leave.pk, [l.pk for l in resp.context["to_decide"]])
        with override_config(LEAVE_FALLBACK_APPROVER=""):
            self.assertFalse(leave.can_user_auth(self.new_boss))

    def test_lead_without_approve_perm_can_decide(self):
        self.unit.leads.add(self.boss)
        OrganisationalUnitMember.objects.filter(unit=self.unit, member=self.boss).update(left_date=None)
        from guardian.shortcuts import remove_perm

        remove_perm("jobtracker.can_approve_leave_requests", self.boss, self.unit)
        self.assertTrue(self._leave().can_user_auth(self.boss))


class ReassignOnManagerChangeTests(_Base):
    def setUp(self):
        super().setUp()
        self.rule = SubscriptionRule.objects.create(
            name="Leave Submitted", notification_type=NotificationTypes.LEAVE_SUBMITTED
        )
        DynamicRuleCriteria.objects.create(
            rule=self.rule, criteria_name="user_manager", parameters={}
        )

    def _subscribers(self, leave):
        return set(
            NotificationSubscription.objects.filter(
                entity_type="LeaveRequest",
                entity_id=leave.pk,
                notification_type=NotificationTypes.LEAVE_SUBMITTED,
            ).values_list("user__email", flat=True)
        )

    def test_pending_request_moves_to_new_manager(self):
        self._set(self.person, manager=self.boss)
        leave = self._leave()
        self.assertEqual(self._subscribers(leave), {self.boss.email})
        self._set(self.person, manager=self.new_boss)
        self.assertEqual(self._subscribers(leave), {self.new_boss.email})

    def test_manager_deactivated_moves_request_to_unit_approvers(self):
        self._set(self.person, manager=self.boss)
        leave = self._leave()
        self._set(self.boss, is_active=False)
        self.assertEqual(self._subscribers(leave), {self.approver.email})

    def test_past_request_left_alone(self):
        self._set(self.person, manager=self.boss)
        leave = self._leave(
            start_date=timezone.now() - timedelta(days=9),
            end_date=timezone.now() - timedelta(days=8),
        )
        self._set(self.person, manager=self.new_boss)
        self.assertEqual(self._subscribers(leave), {self.boss.email})


class SelfEditLockTests(_Base):
    class _Req:
        def __init__(self, user, method="POST"):
            self.user = user
            self.method = method

    def test_self_service_cannot_change_manager_or_allowance(self):
        req = self._Req(User.objects.get(pk=self.person.pk))
        form = EditProfileForm(instance=self.person, current_request=req)
        for f in ("manager", "acting_manager", "contracted_leave", "carry_over_leave"):
            self.assertTrue(form.fields[f].disabled, f)

    def test_manager_can_change_them(self):
        self._set(self.person, manager=self.boss)
        person = User.objects.get(pk=self.person.pk)
        req = self._Req(User.objects.get(pk=self.boss.pk))
        form = EditProfileForm(instance=person, current_request=req)
        self.assertFalse(form.fields["manager"].disabled)

    def test_acting_manager_choices_are_active_only(self):
        self._set(self.new_boss, is_active=False)
        req = self._Req(User.objects.get(pk=self.person.pk))
        form = EditProfileForm(instance=self.person, current_request=req)
        self.assertNotIn(self.new_boss, form.fields["acting_manager"].queryset)


class ManagerImportTests(_Base):
    def setUp(self):
        super().setUp()
        self.admin = User.objects.create_user(email="admin@route.com", password="pw")
        assign_perm("chaotica_utils.manage_user", self.admin)
        self.http = TestHttpClient(HTTP_HOST="localhost")
        self.http.force_login(self.admin)
        self.url = reverse("user_import_managers")

    def _upload(self, body):
        f = SimpleUploadedFile("m.csv", body.encode(), "text/csv")
        return self.http.post(self.url, {"csv_file": f})

    def test_requires_manage_user(self):
        self.http.force_login(self.person)
        self.assertEqual(self.http.get(self.url).status_code, 403)
        self.assertEqual(
            self.http.get(reverse("user_import_managers_template")).status_code, 403
        )

    def test_dry_run_then_apply(self):
        self._set(self.boss, manager=self.new_boss)
        self._set(self.approver, manager=self.boss)
        resp = self._upload(
            "email,manager_email,acting_manager_email\n"
            "person@route.com,Boss@route.com,\n"
            "sd@route.com,boss@route.com,\n"
        )
        self.assertEqual(resp.status_code, 200)
        plan = resp.context["plan"]
        self.assertEqual([e["status"] for e in plan], ["change", "same"])
        # Dry run changed nothing.
        self.assertIsNone(User.objects.get(pk=self.person.pk).manager)

        resp = self.http.post(self.url, {"action": "apply"})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(User.objects.get(pk=self.person.pk).manager, self.boss)
        self.assertTrue(
            AuditEvent.objects.filter(
                target_id=str(self.person.pk), message__contains="manager import"
            ).exists()
        )
        # Session cleared: a second apply has nothing to do.
        self.http.post(self.url, {"action": "apply"})
        self.assertEqual(
            AuditEvent.objects.filter(message__contains="manager import").count(), 1
        )

    def test_failure_reasons(self):
        self._set(self.boss, manager=self.person)
        self._set(self.new_boss, is_active=False)
        resp = self._upload(
            "email,manager_email,acting_manager_email\n"
            "ghost@route.com,boss@route.com,\n"
            "person@route.com,newboss@route.com,\n"
            "person@route.com,nobody@route.com,\n"
            "sd@route.com,sd@route.com,\n"
            "person@route.com,boss@route.com,\n"
            ",boss@route.com,\n"
        )
        reasons = [e.get("reason") for e in resp.context["plan"]]
        self.assertEqual(
            reasons,
            [
                "Unknown person",
                "Manager newboss@route.com is deactivated",
                "Duplicate row for this person",
                "Can't be their own manager",
                "Duplicate row for this person",
                "No email",
            ],
        )

    def test_loop_and_clear(self):
        self._set(self.boss, manager=self.person)
        resp = self._upload(
            "email,manager_email,acting_manager_email\nperson@route.com,boss@route.com,\n"
        )
        self.assertEqual(
            resp.context["plan"][0]["reason"], "Would create a management loop"
        )
        self._set(self.person, acting_manager=self.approver)
        resp = self._upload(
            "email,manager_email,acting_manager_email\nperson@route.com,,-\n"
        )
        self.assertEqual(resp.context["plan"][0]["status"], "change")
        self.http.post(self.url, {"action": "apply"})
        self.assertIsNone(User.objects.get(pk=self.person.pk).acting_manager)

    def test_placeholder_account_is_not_a_manager(self):
        User.objects.get_or_create(email="deleted@chaotica.app")
        resp = self._upload(
            "email,manager_email,acting_manager_email\n"
            "person@route.com,deleted@chaotica.app,\n"
        )
        self.assertEqual(
            resp.context["plan"][0]["reason"], "Unknown manager deleted@chaotica.app"
        )

    def test_missing_email_column_rejected(self):
        resp = self._upload("name,manager_email\nx,y\n")
        self.assertRedirects(resp, self.url, fetch_redirect_response=False)


class RoutedVisibilityTests(_Base):
    """Who a manager-less request is routed to can find, open and decide it."""

    def setUp(self):
        super().setUp()
        self.http = TestHttpClient(HTTP_HOST="localhost")

    def _listed(self, viewer):
        self.http.force_login(viewer)
        return [l.pk for l in self.http.get(reverse("manage_leave")).context["history"]]

    def test_approver_can_open_a_cancelled_request(self):
        leave = self._leave()
        leave.cancel()
        unit_approver = User.objects.create_user(email="ua@route.com", password="pw")
        OrganisationalUnitMember.objects.create(unit=self.unit, member=unit_approver)
        assign_perm("jobtracker.can_approve_leave_requests", unit_approver, self.unit)
        self.assertTrue(LeaveRequest.objects.get(pk=leave.pk).can_user_view(User.objects.get(pk=unit_approver.pk)))

    def test_self_managed_person_is_routed_and_listed(self):
        from guardian.shortcuts import remove_perm

        remove_perm("jobtracker.can_approve_leave_requests", self.approver, self.unit)
        self._set(self.person, manager=self.person)
        leave = self._leave()
        self.assertEqual(list(leave.get_approvers()), [self.approver])
        self.assertIn(leave.pk, self._listed(User.objects.get(pk=self.approver.pk)))

    def test_fallback_email_is_case_and_space_insensitive_and_scoped(self):
        self.unit.leads.clear()
        OrganisationalUnitMember.objects.get(unit=self.unit, member=self.approver).roles.clear()
        # Clearing roles resyncs unit perms (so the direct grant went too): give
        # the approve perm back, without any role.
        assign_perm("jobtracker.can_approve_leave_requests", self.approver, self.unit)
        routed = self._leave()
        # Someone in a unit that does have a lead isn't routed to the fallback.
        other_unit = OrganisationalUnit.objects.create(name="Led unit")
        led = User.objects.create_user(email="led@route.com", password="pw")
        OrganisationalUnitMember.objects.create(unit=other_unit, member=led)
        OrganisationalUnitMember.objects.create(unit=other_unit, member=self.boss)
        other_unit.leads.add(self.boss)
        not_routed = self._leave(user=led)
        with override_config(LEAVE_FALLBACK_APPROVER="  NewBoss@Route.com "):
            self.assertEqual(list(routed.get_approvers()), [self.new_boss])
            listed = self._listed(User.objects.get(pk=self.new_boss.pk))
            self.assertIn(routed.pk, listed)
            self.assertNotIn(not_routed.pk, listed)

    def test_blank_fallback_setting_matches_nobody(self):
        blank = User.objects.create_user(email="blank@route.com", password="pw")
        User.objects.filter(pk=blank.pk).update(email="")
        from chaotica_utils.models.leave import leave_routed_requester_ids

        with override_config(LEAVE_FALLBACK_APPROVER=""):
            self.assertEqual(leave_routed_requester_ids(User.objects.get(pk=blank.pk)), set())

    def test_lead_who_left_the_unit_is_not_routed_to(self):
        OrganisationalUnitMember.objects.filter(unit=self.unit, member=self.approver).update(left_date=timezone.now())
        self.assertNotIn(self.approver, list(self._leave().get_approvers()))
