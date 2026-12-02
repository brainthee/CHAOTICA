"""Manager side: reviewing, approving, declining (with reason), reconsidering."""

from datetime import timedelta

from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone
from guardian.shortcuts import assign_perm

from chaotica_utils.enums import LeaveRequestTypes
from chaotica_utils.models import User
from chaotica_utils.models.leave import LeaveRequest
from jobtracker.models import OrganisationalUnit, OrganisationalUnitMember


class ManageLeaveTests(TestCase):
    def setUp(self):
        User.objects.create_user(email="root@mgr.com", password="pw")
        self.unit = OrganisationalUnit.objects.create(name="Mgr Unit")
        self.boss = User.objects.create_user(email="boss@mgr.com", password="pw")
        self.person = User.objects.create_user(email="person@mgr.com", password="pw")
        self.person.manager = self.boss
        self.person.save()
        self.viewer = User.objects.create_user(email="viewer@mgr.com", password="pw")
        OrganisationalUnitMember.objects.create(unit=self.unit, member=self.person)
        OrganisationalUnitMember.objects.create(unit=self.unit, member=self.viewer)
        assign_perm("jobtracker.can_view_all_leave_requests", self.viewer, self.unit)
        self.leave = LeaveRequest.objects.create(
            user=self.person,
            start_date=timezone.now() + timedelta(days=30),
            end_date=timezone.now() + timedelta(days=32),
            type_of_leave=LeaveRequestTypes.ANNUAL_LEAVE,
        )
        self.url = reverse("manage_leave_auth_request", args=[self.leave.pk])
        self.http = Client(HTTP_HOST="localhost")

    def _post(self, user, **data):
        self.http.force_login(user)
        return self.http.post(self.url, data)

    def test_manage_page_lists_request_to_decide(self):
        self.http.force_login(self.boss)
        resp = self.http.get(reverse("manage_leave"))
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(resp.context["to_decide"]), 1)

    def test_decline_with_reason_then_approve_instead(self):
        resp = self._post(self.boss, user_action="reject_action", reason="Release week")
        self.assertTrue(resp.json()["form_is_valid"])
        self.leave.refresh_from_db()
        self.assertTrue(self.leave.declined)
        self.assertEqual(self.leave.decline_reason, "Release week")

        resp = self._post(self.boss, user_action="approve_action")
        self.assertTrue(resp.json()["form_is_valid"])
        self.leave.refresh_from_db()
        self.assertTrue(self.leave.authorised)
        self.assertFalse(self.leave.declined)
        self.assertEqual(self.leave.decline_reason, "")
        self.assertIsNotNone(self.leave.timeslot_id)

    def test_deciding_twice_reports_nothing_changed(self):
        self._post(self.boss, user_action="approve_action")
        resp = self._post(self.boss, user_action="approve_action")
        self.assertFalse(resp.json()["form_is_valid"])

    def test_viewer_can_see_but_not_decide(self):
        self.http.force_login(self.viewer)
        self.assertEqual(self.http.get(self.url).status_code, 200)
        self.assertEqual(self._post(self.viewer, user_action="approve_action").status_code, 403)
        self.leave.refresh_from_db()
        self.assertFalse(self.leave.authorised)

    def test_outsider_gets_403(self):
        outsider = User.objects.create_user(email="out@mgr.com", password="pw")
        self.http.force_login(outsider)
        self.assertEqual(self.http.get(self.url).status_code, 403)

    def test_own_leave_pages_render(self):
        self.http.force_login(self.person)
        self.assertEqual(self.http.get(reverse("view_own_leave")).status_code, 200)
        self.assertEqual(self.http.get(reverse("request_own_leave")).status_code, 200)

    def test_unit_approver_sees_and_decides_without_view_perm(self):
        unit_mgr = User.objects.create_user(email="unitmgr@mgr.com", password="pw")
        assign_perm("jobtracker.can_approve_leave_requests", unit_mgr, self.unit)
        self.http.force_login(unit_mgr)
        resp = self.http.get(reverse("manage_leave"))
        self.assertEqual([l.pk for l in resp.context["decide_units"]], [self.leave.pk])
        self.assertEqual(resp.context["decide_reports"], [])
        self.assertEqual([u.pk for u in resp.context["decide_units"][0].decide_via_units], [self.unit.pk])
        self.assertContains(resp, "Others in your units")
        self.assertTrue(self._post(unit_mgr, user_action="approve_action").json()["form_is_valid"])

    def test_direct_report_grouped_under_reports(self):
        self.http.force_login(self.boss)
        resp = self.http.get(reverse("manage_leave"))
        self.assertEqual([l.pk for l in resp.context["decide_reports"]], [self.leave.pk])
        self.assertEqual(resp.context["decide_units"], [])

    def test_cancelling_approved_leave_keeps_the_request(self):
        from jobtracker.models import TimeSlot

        self.leave.authorise(self.boss)
        slot_id = self.leave.timeslot_id
        self.http.force_login(self.person)
        resp = self.http.post(reverse("cancel_own_leave", args=[self.leave.pk]), {"user_action": "approve_action"})
        self.assertTrue(resp.json()["form_is_valid"])
        self.leave.refresh_from_db()
        self.assertTrue(self.leave.cancelled)
        self.assertIsNone(self.leave.timeslot_id)
        self.assertFalse(TimeSlot.objects.filter(pk=slot_id).exists())

    def test_stale_copy_cannot_decline_after_approval(self):
        stale = LeaveRequest.objects.get(pk=self.leave.pk)
        self.assertTrue(self.leave.authorise(self.boss))
        self.assertFalse(stale.decline(self.boss, reason="late"))
        self.leave.refresh_from_db()
        self.assertTrue(self.leave.authorised)
        self.assertFalse(self.leave.declined)

    def test_approve_instead_refused_when_dates_now_taken(self):
        self.leave.decline(self.boss)
        again = LeaveRequest.objects.create(
            user=self.person, start_date=self.leave.start_date, end_date=self.leave.end_date,
            type_of_leave=LeaveRequestTypes.ANNUAL_LEAVE,
        )
        self.assertTrue(again.authorise(self.boss))
        resp = self._post(self.boss, user_action="approve_action")
        self.assertFalse(resp.json()["form_is_valid"])
        self.assertIn("already have leave", resp.json()["message"])
        self.leave.refresh_from_db()
        self.assertTrue(self.leave.declined)

    def test_each_approval_gets_its_own_slot(self):
        twin = LeaveRequest.objects.create(
            user=self.person, start_date=self.leave.start_date, end_date=self.leave.end_date,
            type_of_leave=LeaveRequestTypes.ANNUAL_LEAVE,
        )
        self.leave.authorise(self.boss)
        twin.authorise(self.boss)
        self.assertNotEqual(self.leave.timeslot_id, twin.timeslot_id)
        twin.cancel()
        self.assertTrue(LeaveRequest.objects.filter(pk=self.leave.pk, authorised=True).exists())

    def test_decline_reason_kept_out_of_shared_notification(self):
        from unittest import mock

        with mock.patch("chaotica_utils.models.leave.send_notifications") as sent:
            self.leave.decline(self.boss, reason="Private detail")
        self.assertNotIn("Private detail", sent.call_args[0][0].message)
        self.http.force_login(self.person)
        self.assertContains(self.http.get(reverse("view_own_leave")), "Private detail")

    def test_also_off_limited_to_what_the_viewer_may_see(self):
        colleague = User.objects.create_user(email="colleague@mgr.com", password="pw")
        OrganisationalUnitMember.objects.create(unit=self.unit, member=colleague)
        other_report = User.objects.create_user(email="report2@mgr.com", password="pw")
        other_report.manager = self.boss
        other_report.save()
        for who in (colleague, other_report):
            LeaveRequest.objects.create(
                user=who, start_date=self.leave.start_date, end_date=self.leave.end_date,
                type_of_leave=LeaveRequestTypes.ANNUAL_LEAVE,
            )
        # The manager has no rights in the unit: only their own report shows.
        self.assertEqual({l.user for l in self.leave.overlapping_team_leave(self.boss)}, {other_report})
        # The unit viewer sees unit colleagues, not the manager's other team.
        self.assertEqual({l.user for l in self.leave.overlapping_team_leave(self.viewer)}, {colleague})

    def test_request_page_marks_existing_leave(self):
        self.http.force_login(self.person)
        resp = self.http.get(reverse("request_own_leave"))
        self.assertEqual(resp.status_code, 200)
        self.assertIn(self.leave.local_start_day.isoformat(), resp.context["existing_leave_days"])

    def test_cancelling_keeps_a_slot_another_request_shares(self):
        self.leave.authorise(self.boss)
        legacy = LeaveRequest.objects.create(
            user=self.person, start_date=self.leave.start_date, end_date=self.leave.end_date,
            type_of_leave=LeaveRequestTypes.ANNUAL_LEAVE, authorised=True, timeslot=self.leave.timeslot,
        )
        self.assertTrue(self.leave.cancel())
        legacy.refresh_from_db()
        self.assertTrue(legacy.authorised)
        self.assertIsNotNone(legacy.timeslot_id)

    def test_declined_request_cannot_be_cancelled(self):
        self.leave.decline(self.boss)
        self.assertFalse(self.leave.can_cancel())
        self.assertFalse(self.leave.cancel())

    def test_approve_with_a_reason_is_refused(self):
        resp = self._post(self.boss, user_action="approve_action", reason="oops")
        self.assertFalse(resp.json()["form_is_valid"])
        self.assertIn("Clear it to approve", resp.json()["html_form"])
        self.leave.refresh_from_db()
        self.assertFalse(self.leave.authorised)

    def test_failed_approve_instead_is_explained_in_the_modal(self):
        self.leave.decline(self.boss)
        LeaveRequest.objects.create(
            user=self.person, start_date=self.leave.start_date, end_date=self.leave.end_date,
            type_of_leave=LeaveRequestTypes.ANNUAL_LEAVE, authorised=True,
        )
        resp = self._post(self.boss, user_action="approve_action")
        self.assertIn("already have leave", resp.json()["html_form"])

    def test_decline_reason_hidden_from_other_viewers(self):
        self.leave.decline(self.boss, reason="Private detail")
        self.http.force_login(self.viewer)
        self.assertNotIn("Private detail", self.http.get(self.url).json()["html_form"])
        self.http.force_login(self.boss)
        self.assertIn("Private detail", self.http.get(self.url).json()["html_form"])

    def test_inline_decision_returns_just_the_outcome(self):
        resp = self._post(self.boss, user_action="approve_action", inline="1")
        self.assertTrue(resp.json()["form_is_valid"])
        self.assertNotIn("html_form", resp.json())

    def test_fresh_request_form_starts_with_no_dates(self):
        self.http.force_login(self.person)
        resp = self.http.get(reverse("request_own_leave"))
        self.assertContains(resp, "Pick your dates")
        self.assertNotContains(resp, "notice")
