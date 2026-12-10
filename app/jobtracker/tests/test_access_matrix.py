"""Cross-unit access matrix (Phase 0 of docs/planning/unit_silos.md).

Two units share a client. Each test states the INTENDED access for one viewer
on one surface. Behaviour that is wrong today is marked ``expectedFailure``
with its plan ID (L* = leak, P* = unit-permission bug): the fix removes the
decorator, so the matrix records the rule and proves the fix in one place.

Cast:
    unit A ("Alpha")  - a_consultant (Consultant), a_scheduler (Scheduler),
                        borrowed (Consultant, booked on Bravo's job = guest)
    unit B ("Bravo")  - b_consultant (Consultant)
    client "Shared Client" has a job in each unit.
"""

import json
import os
from datetime import timedelta

from django.conf import settings
from django.test import TestCase, Client as TestClient
from django.urls import reverse
from django.utils import timezone

from chaotica_utils.enums import GlobalRoles
from chaotica_utils.models import Group, User
from jobtracker import schedule_history
from jobtracker.enums import (
    DefaultTimeSlotTypes,
    PhaseStatuses,
    TimeSlotDeliveryRole,
)
from jobtracker.models import (
    Client,
    Job,
    OrganisationalUnit,
    OrganisationalUnitMember,
    OrganisationalUnitRole,
    Phase,
    ScheduleActionType,
    TimeSlot,
    TimeSlotType,
)

def expectedFailure_L(plan_id):
    """``unittest.expectedFailure`` tagged with the plan item that fixes it
    (docs/planning/unit_silos.md). Remove it in that fix's commit."""
    from unittest import expectedFailure

    def deco(fn):
        fn.plan_id = plan_id
        # ACCESS_MATRIX_STRICT=1 runs them unwrapped, to read why each fails.
        if os.environ.get("ACCESS_MATRIX_STRICT"):
            return fn
        return expectedFailure(fn)

    return deco


B_JOB = "Bravo Secret Job"
B_OTHER_JOB = "Bravo Other Job"
B_PHASE = "Bravo Secret Phase"
B_OTHER_PHASE = "Bravo Other Phase"


def _global_user_group():
    grp = Group.objects.get(
        name=settings.GLOBAL_GROUP_PREFIX + dict(GlobalRoles.CHOICES)[GlobalRoles.USER]
    )
    grp.sync_global_permissions()
    return grp


def _role(name):
    role, _ = OrganisationalUnitRole.objects.get_or_create(name=name)
    role.sync_default_permissions()
    return role


class AccessMatrixBase(TestCase):
    # Built once per class (each test gets fresh copies, and its database
    # changes roll back): most of the suite's classes share this cast.
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        # First user is auto-promoted to superuser: keep it out of the cast.
        cls.root = User.objects.create_user(email="root@test.com", password="pw12345")
        user_group = _global_user_group()

        cls.alpha = OrganisationalUnit.objects.create(name="Alpha")
        cls.bravo = OrganisationalUnit.objects.create(name="Bravo")
        consultant, scheduler = _role("Consultant"), _role("Scheduler")

        def person(email, unit, *roles):
            u = User.objects.create_user(email=email, password="pw12345")
            u.groups.add(user_group)
            m = OrganisationalUnitMember.objects.create(unit=unit, member=u)
            m.roles.add(*roles)
            unit.sync_permissions(users=[u.pk])
            return User.objects.get(pk=u.pk)

        cls.a_consultant = person("a.consultant@test.com", cls.alpha, consultant)
        cls.a_scheduler = person("a.scheduler@test.com", cls.alpha, scheduler)
        cls.borrowed = person("borrowed@test.com", cls.alpha, consultant)
        cls.b_consultant = person("b.consultant@test.com", cls.bravo, consultant)

        cls.client_obj = Client.objects.create(name="Shared Client")

        def job(unit, title, phase_title):
            j = Job.objects.create(unit=unit, client=cls.client_obj, title=title,
                                   created_by=cls.root, account_manager=cls.root)
            p = Phase.objects.create(job=j, title=phase_title,
                                     status=PhaseStatuses.SCHEDULED_CONFIRMED)
            return j, p

        cls.job_a, cls.phase_a = job(cls.alpha, "Alpha Job", "Alpha Phase")
        cls.job_b, cls.phase_b = job(cls.bravo, B_JOB, B_PHASE)
        cls.job_b2, cls.phase_b2 = job(cls.bravo, B_OTHER_JOB, B_OTHER_PHASE)

        # Monday of next week, so every booking lands on a working day.
        next_week = timezone.now() + timedelta(days=7)
        cls.start = (next_week - timedelta(days=next_week.weekday())).replace(
            hour=9, minute=0, second=0, microsecond=0
        )
        cls.end = cls.start + timedelta(hours=8)
        cls.b_slot = cls._make_slot(cls.b_consultant, cls.phase_b)
        cls.b_other_slot = cls._make_slot(cls.b_consultant, cls.phase_b2, days=1)
        cls.borrowed_slot = cls._make_slot(cls.borrowed, cls.phase_b)  # the guest booking
        cls.a_slot = cls._make_slot(cls.a_consultant, cls.phase_a)

    @classmethod
    def _make_slot(cls, user, phase, days=0):
        return TimeSlot.objects.create(
            user=user, phase=phase, deliveryRole=TimeSlotDeliveryRole.DELIVERY,
            slot_type=TimeSlotType.get_builtin_object(DefaultTimeSlotTypes.DELIVERY),
            start=cls.start + timedelta(days=days), end=cls.end + timedelta(days=days),
        )

    def _slot(self, user, phase, days=0):
        return self._make_slot(user, phase, days=days)

    def http(self, user):
        c = TestClient(HTTP_HOST="localhost")
        c.force_login(user)
        return c

    def window(self):
        return {
            "start": (self.start - timedelta(days=1)).date().isoformat(),
            "end": (self.end + timedelta(days=3)).date().isoformat(),
        }


class JobPageMatrix(AccessMatrixBase):
    def test_other_units_job_is_refused(self):
        resp = self.http(self.a_consultant).get(reverse("job_detail", kwargs={"slug": self.job_b.slug}))
        self.assertIn(resp.status_code, (403, 404))

    def test_own_units_job_is_visible(self):
        resp = self.http(self.a_consultant).get(reverse("job_detail", kwargs={"slug": self.job_a.slug}))
        self.assertEqual(resp.status_code, 200)

    def test_borrowed_guest_sees_the_job_they_are_on(self):
        resp = self.http(self.borrowed).get(reverse("job_detail", kwargs={"slug": self.job_b.slug}))
        self.assertEqual(resp.status_code, 200)

    def test_borrowed_guest_doesnt_see_the_units_other_jobs(self):
        resp = self.http(self.borrowed).get(reverse("job_detail", kwargs={"slug": self.job_b2.slug}))
        self.assertIn(resp.status_code, (403, 404))

    def test_job_api_scope(self):
        data = self.http(self.a_consultant).get("/api/v1/jobs/").json()
        titles = {r["title"] for r in data["results"]}
        self.assertIn("Alpha Job", titles)
        self.assertNotIn(B_JOB, titles)


class ScheduleMatrix(AccessMatrixBase):
    def test_scheduler_people_are_own_units(self):
        data = self.http(self.a_consultant).get("/api/v1/schedule/", self.window()).json()
        people = {u["user"] for u in data["users"]}
        self.assertIn(self.borrowed.pk, people)
        self.assertNotIn(self.b_consultant.pk, people)

    def test_other_units_bookings_never_in_global_schedule(self):
        body = self.http(self.a_consultant).get("/api/v1/schedule/", self.window()).content.decode()
        self.assertNotIn(B_OTHER_JOB, body)
        self.assertNotIn(B_OTHER_PHASE, body)

    def test_raw_timeslots_api_scope(self):
        data = self.http(self.a_consultant).get("/api/v1/timeslots/").json()
        owners = {r["user"]["id"] if isinstance(r["user"], dict) else r["user"] for r in data["results"]}
        self.assertNotIn(self.b_consultant.pk, owners)

    def test_guest_job_schedule_hides_team_members_other_work(self):
        # The borrowed guest may see job B's schedule, but not what Bravo's
        # people are doing on Bravo's other jobs.
        params = dict(self.window())
        body = self.http(self.borrowed).get(
            "/api/v1/jobs/{}/schedule/".format(self.job_b.pk), params
        )
        self.assertEqual(body.status_code, 200)  # the guest may see job B's schedule
        body = body.content.decode()
        self.assertIn(B_PHASE, body)
        self.assertNotIn(B_OTHER_PHASE, body)

    def test_guest_job_schedule_shows_other_work_as_busy(self):
        from jobtracker.models import TimeSlotComment

        TimeSlotComment.objects.create(user=self.b_consultant, start=self.start, end=self.end,
                                       comment="Bravo private note")
        data = self.http(self.borrowed).get(
            "/api/v1/jobs/{}/schedule/".format(self.job_b.pk), self.window()
        ).json()
        rows = {r["id"]: r for r in data["timeslots"]}
        other = rows[self.b_other_slot.pk]  # still drawn, so the gap can be trusted
        self.assertTrue(other["redacted"])
        self.assertEqual(other["display"]["title"], "Busy")
        self.assertIsNone(other["phase"])
        self.assertFalse(rows[self.b_slot.pk]["redacted"])  # job B's own work
        self.assertNotIn(str(self.phase_b2.pk), data["refs"]["phases"])
        self.assertNotIn("Bravo private note", json.dumps(data["comments"]))

    def test_guest_job_deltas_show_other_work_as_busy(self):
        from jobtracker.models import ScheduleAction

        since = timezone.now() - timedelta(minutes=1)
        before = [schedule_history.snapshot(self.b_slot), schedule_history.snapshot(self.b_other_slot)]
        for slot in (self.b_slot, self.b_other_slot):
            slot.end = slot.end - timedelta(hours=1)
            slot.save()
        after = [schedule_history.snapshot(self.b_slot), schedule_history.snapshot(self.b_other_slot)]
        action = schedule_history.record(self.root, ScheduleActionType.UPDATE, before, after)
        ScheduleAction.objects.filter(pk=action.pk).update(job=self.job_b)  # a job-B action
        data = self.http(self.borrowed).get(
            "/api/v1/schedule/deltas/", {"since": since.isoformat(), "job": self.job_b.pk}
        ).json()
        rows = {r["id"]: r for d in data["deltas"] for r in d["timeslots"]}
        self.assertFalse(rows[self.b_slot.pk]["redacted"])
        self.assertTrue(rows[self.b_other_slot.pk]["redacted"])
        self.assertNotIn(B_OTHER_PHASE, json.dumps(data))

    def test_live_updates_are_filtered_per_viewer(self):
        from jobtracker.utils import SlotDetailVisibility

        before = [schedule_history.snapshot(self.b_slot), schedule_history.snapshot(self.b_other_slot)]
        for slot in (self.b_slot, self.b_other_slot):
            slot.end = slot.end - timedelta(hours=1)
            slot.save()
        after = [schedule_history.snapshot(self.b_slot), schedule_history.snapshot(self.b_other_slot)]
        action = schedule_history.record(self.root, ScheduleActionType.UPDATE, before, after)
        delta = schedule_history.build_delta(action)

        # Job B's board, watched by the borrowed guest.
        guest = schedule_history.filter_delta_for_viewer(
            delta, SlotDetailVisibility(self.borrowed, jobs=[self.job_b.pk])
        )
        rows = {r["id"]: r for r in guest["upserts"]}
        self.assertFalse(rows[self.b_slot.pk].get("redacted", False))
        self.assertTrue(rows[self.b_other_slot.pk]["redacted"])
        self.assertNotIn(B_OTHER_PHASE, json.dumps(guest))
        self.assertNotIn("_scope", json.dumps(guest))

        # The global board shows only its own people.
        board = schedule_history.filter_delta_for_viewer(
            delta, SlotDetailVisibility(self.a_consultant), people_only=True
        )
        self.assertEqual(board["upserts"], [])

    def test_own_unit_job_schedule_shows_other_work(self):
        data = self.http(self.b_consultant).get(
            "/api/v1/jobs/{}/schedule/".format(self.job_b.pk), self.window()
        ).json()
        rows = {r["id"]: r for r in data["timeslots"]}
        self.assertFalse(rows[self.b_other_slot.pk]["redacted"])
        self.assertIn(B_OTHER_PHASE, json.dumps(data))

    def test_overlap_warning_doesnt_reveal_another_units_bookings(self):
        # A's scheduler batch-books Bravo's consultant (and an A person) on
        # Alpha's job over Bravo's booking: the clash message must not name it.
        resp = self.http(self.a_scheduler).post(
            reverse("create_scheduler_phase_slot")
            + "?job={}&phase={}&batch_users={},{}".format(
                self.job_a.pk, self.phase_a.pk, self.b_consultant.pk, self.a_consultant.pk
            ),
            {
                "user": self.b_consultant.pk,
                "phase": self.phase_a.pk,
                "deliveryRole": TimeSlotDeliveryRole.DELIVERY,
                "start": self.start.strftime("%Y-%m-%d %H:%M:%S"),
                "end": self.end.strftime("%Y-%m-%d %H:%M:%S"),
            },
        )
        body = resp.content.decode()
        self.assertIn("Overlapping", body)  # the clash is reported...
        self.assertNotIn(B_PHASE, body)  # ...without naming Bravo's work

    def test_history_doesnt_reveal_another_units_items(self):
        # One action that moves A's consultant's booking and moves Bravo's
        # booking between Bravo's phases (labels appear on "Work" changes).
        before = [schedule_history.snapshot(self.a_slot), schedule_history.snapshot(self.b_slot)]
        self.a_slot.end = self.a_slot.end - timedelta(hours=1)
        self.a_slot.save()
        self.b_slot.phase = self.phase_b2
        self.b_slot.save()
        after = [schedule_history.snapshot(self.a_slot), schedule_history.snapshot(self.b_slot)]
        schedule_history.record(self.root, ScheduleActionType.UPDATE, before, after)
        data = self.http(self.a_consultant).get("/api/v1/schedule/actions/").json()
        rows = data if isinstance(data, list) else data["results"]
        self.assertEqual(len(rows), 1)  # listed: A's item is visible...
        body = json.dumps(rows)
        self.assertNotIn(B_OTHER_PHASE, body)  # ...but not Bravo's item
        self.assertNotIn(B_PHASE, body)


    def test_overlap_warning_names_own_units_bookings(self):
        resp = self.http(self.a_scheduler).post(
            reverse("create_scheduler_phase_slot")
            + "?job={}&phase={}&batch_users={},{}".format(
                self.job_a.pk, self.phase_a.pk, self.a_consultant.pk, self.borrowed.pk
            ),
            {
                "user": self.a_consultant.pk,
                "phase": self.phase_a.pk,
                "deliveryRole": TimeSlotDeliveryRole.DELIVERY,
                "start": self.start.strftime("%Y-%m-%d %H:%M:%S"),
                "end": self.end.strftime("%Y-%m-%d %H:%M:%S"),
            },
        )
        body = resp.content.decode()
        self.assertIn("Alpha Phase", body)  # A's own booking is named
        self.assertIn(B_PHASE, body)  # so is A's member's (borrowed) booking

    def _book_destructively(self, person):
        return self.http(self.a_scheduler).post(
            reverse("create_scheduler_phase_slot")
            + "?job={}&phase={}&resource_id={}".format(self.job_a.pk, self.phase_a.pk, person.pk),
            {
                "user": person.pk,
                "phase": self.phase_a.pk,
                "deliveryRole": TimeSlotDeliveryRole.DELIVERY,
                "start": self.start.strftime("%Y-%m-%d %H:%M:%S"),
                "end": self.end.strftime("%Y-%m-%d %H:%M:%S"),
                "overlap_mode": "destructive",
            },
        )

    def test_clear_and_book_cant_delete_another_units_bookings(self):
        # Booking the borrowed person "clearing" their day would delete
        # Bravo's booking, which A's scheduler can't schedule (or see).
        resp = self._book_destructively(self.borrowed)
        self.assertFalse(resp.json()["form_is_valid"])
        self.assertNotIn(B_PHASE, resp.content.decode())
        self.assertTrue(TimeSlot.objects.filter(pk=self.borrowed_slot.pk).exists())

    def test_clear_and_book_clears_own_units_bookings(self):
        resp = self._book_destructively(self.a_consultant)
        self.assertTrue(resp.json()["form_is_valid"])
        self.assertFalse(TimeSlot.objects.filter(pk=self.a_slot.pk).exists())

    def test_clear_range_keeps_another_units_bookings(self):
        url = reverse("clear_scheduler_range") + "?start={}&end={}&resource_id={}".format(
            self.start.strftime("%Y-%m-%d"), (self.end + timedelta(days=1)).strftime("%Y-%m-%d"),
            self.borrowed.pk,
        )
        c = self.http(self.a_scheduler)
        preview = c.get(url).json()["html_form"]
        self.assertNotIn(B_PHASE, preview)
        self.assertIn("work you can", preview)
        self.assertTrue(c.post(url, {"user_action": "approve_action"}).json()["form_is_valid"])
        self.assertTrue(TimeSlot.objects.filter(pk=self.borrowed_slot.pk).exists())

    def test_clear_range_needs_rights_over_someone_in_no_unit(self):
        loner = User.objects.create_user(email="loner@test.com", password="pw12345")
        url = reverse("clear_scheduler_range") + "?start={}&end={}&resource_id={}".format(
            self.start.strftime("%Y-%m-%d"), self.end.strftime("%Y-%m-%d"), loner.pk,
        )
        self.assertEqual(self.http(self.a_scheduler).get(url).status_code, 403)

    def test_slot_labels_for_a_viewer(self):
        from jobtracker.utils import BUSY_LABEL, UNAVAILABLE_LABEL, label_slots_for

        leave = TimeSlot.objects.create(
            user=self.b_consultant,
            slot_type=TimeSlotType.get_builtin_object(DefaultTimeSlotTypes.LEAVE),
            start=self.start + timedelta(days=2), end=self.end + timedelta(days=2),
        )
        slots = [self.a_slot, self.borrowed_slot, self.b_slot, self.b_other_slot, leave]

        labels = [s.viewer_label for s in label_slots_for(self.a_scheduler, slots)]
        self.assertEqual(labels, [str(self.a_slot), str(self.borrowed_slot),
                                  BUSY_LABEL, BUSY_LABEL, UNAVAILABLE_LABEL])
        # The borrowed guest may see job B, so B's booking on it, not B's other job.
        labels = [s.viewer_label for s in label_slots_for(self.borrowed, slots)]
        self.assertEqual(labels[2:], [str(self.b_slot), BUSY_LABEL, UNAVAILABLE_LABEL])


    def test_creating_a_comment_succeeds_and_is_undoable(self):
        # Bug #114: the comment was saved, then the history snapshot treated it
        # as a booking and the request failed with a server error.
        start = self.start + timedelta(days=2)
        resp = self.http(self.a_scheduler).post(
            reverse("create_scheduler_comment") + "?resource_id={}".format(self.a_consultant.pk),
            {"user": self.a_consultant.pk, "comment": "Client call",
             "start": start.strftime("%Y-%m-%d %H:%M:%S"),
             "end": (start + timedelta(hours=2)).strftime("%Y-%m-%d %H:%M:%S")},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(json.loads(resp.content)["form_is_valid"])
        from jobtracker.models import ScheduleAction

        action = ScheduleAction.objects.latest("pk")
        self.assertEqual(action.payload[0]["model"], "timeslotcomment")


class FilterAndLookupMatrix(AccessMatrixBase):
    def test_scheduler_filter_ignores_jobs_the_viewer_cant_see(self):
        from jobtracker.forms import SchedulerFilter

        form = SchedulerFilter(
            {"jobs": [self.job_a.pk, self.job_b.pk], "phases": [self.phase_b.pk]},
            user=self.a_consultant,
        )
        self.assertTrue(form.is_valid())
        self.assertEqual(list(form.cleaned_data["jobs"]), [self.job_a])
        self.assertEqual(list(form.cleaned_data["phases"]), [])

    def test_scheduler_page_doesnt_echo_another_units_job(self):
        resp = self.http(self.a_consultant).get(reverse("view_scheduler"), {"jobs": self.job_b.pk})
        self.assertNotContains(resp, B_JOB)

    def test_project_lookup_follows_the_project_list_rule(self):
        from jobtracker.models import Project

        Project.objects.create(unit=self.bravo, title="Bravo Project", created_by=self.root)
        url = reverse("project-autocomplete")
        nobody = User.objects.create_user(email="nobody@test.com", password="pw12345")
        self.assertEqual(self.http(nobody).get(url, {"term": "Bravo"}).json()["results"], [])


class BillingCodeMatrix(AccessMatrixBase):
    def test_shared_clients_codes_follow_the_work(self):
        from jobtracker.models import BillingCode, BillingCodeAssignment

        a_code = BillingCode.objects.create(code="SHARED-ALPHA", client=self.client_obj)
        b_code = BillingCode.objects.create(code="SHARED-BRAVO", client=self.client_obj)
        spare = BillingCode.objects.create(code="SHARED-SPARE", client=self.client_obj)
        BillingCodeAssignment.objects.create(code=a_code, job=self.job_a)
        BillingCodeAssignment.objects.create(code=b_code, phase=self.phase_b)

        alpha = set(BillingCode.objects.for_user(self.a_consultant))
        self.assertIn(a_code, alpha)
        self.assertIn(spare, alpha)  # not on any work yet: can be picked
        self.assertNotIn(b_code, alpha)
        self.assertIn(b_code, set(BillingCode.objects.for_user(self.b_consultant)))

    def test_search_only_returns_reachable_codes(self):
        from chaotica_utils.selectors.search import site_search
        from guardian.shortcuts import assign_perm
        from jobtracker.models import BillingCode, BillingCodeAssignment

        b_code = BillingCode.objects.create(code="SHARED-BRAVO", client=self.client_obj)
        BillingCodeAssignment.objects.create(code=b_code, job=self.job_b)
        assign_perm("jobtracker.view_billingcode", self.a_consultant)
        user = User.objects.get(pk=self.a_consultant.pk)
        self.assertEqual(site_search(user, "shared-bravo")["billing_codes"], [])


class TeamMatrix(AccessMatrixBase):
    def test_team_debrief_shows_other_units_work_as_busy(self):
        # Anyone may create a team and add anyone; the owner mustn't see
        # what members do for units the owner can't see.
        from jobtracker.models import Team, TeamMember

        team = Team.objects.create(name="Mixed team", slug="mixed-team")
        team.owners.add(self.a_consultant)
        from guardian.shortcuts import assign_perm

        assign_perm("jobtracker.view_team", self.a_consultant, team)
        joined = timezone.now().date() - timedelta(days=1)
        TeamMember.objects.create(team=team, user=self.b_consultant, joined_at=joined)
        TeamMember.objects.create(team=team, user=self.a_consultant, joined_at=joined)
        week = 1  # bookings are next week
        resp = self.http(self.a_consultant).get(
            reverse("team_debrief_partial", kwargs={"slug": team.slug}), {"week": week}
        )
        self.assertEqual(resp.status_code, 200)
        html = resp.json()["html"]
        self.assertIn("Busy", html)
        self.assertNotIn(self.phase_b.phase_id, html)
        self.assertNotIn(B_PHASE, html)
        self.assertIn(self.phase_a.phase_id, html)  # own unit's work is named


class ClientAndProfileMatrix(AccessMatrixBase):
    def test_shared_client_is_visible(self):
        resp = self.http(self.a_consultant).get(reverse("client_detail", kwargs={"slug": self.client_obj.slug}))
        self.assertEqual(resp.status_code, 200)

    def test_shared_client_page_hides_other_units_jobs(self):
        resp = self.http(self.a_consultant).get(reverse("client_detail", kwargs={"slug": self.client_obj.slug}))
        self.assertContains(resp, "Alpha Job")
        self.assertNotContains(resp, B_JOB)

    def test_client_schedule_export_only_has_viewable_jobs(self):
        import io

        from openpyxl import load_workbook

        resp = self.http(self.a_consultant).post(
            reverse("client_schedule_export", kwargs={"slug": self.client_obj.slug}),
            {"start_date": (self.start - timedelta(days=1)).date().isoformat(),
             "end_date": (self.end + timedelta(days=3)).date().isoformat()},
        )
        self.assertEqual(resp.status_code, 200)
        content = b"".join(resp.streaming_content) if resp.streaming else resp.content
        wb = load_workbook(io.BytesIO(content))
        cells = " ".join(str(c.value) for ws in wb for row in ws.iter_rows() for c in row if c.value)
        self.assertIn("Alpha Phase", cells)
        self.assertNotIn(B_PHASE, cells)
        self.assertNotIn(B_OTHER_PHASE, cells)

    def test_profile_hides_jobs_the_viewer_cant_see(self):
        resp = self.http(self.a_consultant).get(reverse("user_profile", kwargs={"email": self.b_consultant.email}))
        self.assertNotContains(resp, B_JOB)

    def test_feedback_summary_needs_permission(self):
        resp = self.http(self.a_consultant).get(
            reverse("user_feedback_summary", kwargs={"email": self.b_consultant.email})
        )
        self.assertIn(resp.status_code, (403, 404))


    def test_profile_still_lists_shared_work(self):
        # Bravo's consultant sees their own jobs on their own profile.
        resp = self.http(self.b_consultant).get(reverse("user_profile", kwargs={"email": self.b_consultant.email}))
        self.assertContains(resp, B_JOB)

    def test_feedback_summary_for_self_and_manager(self):
        url = reverse("user_feedback_summary", kwargs={"email": self.b_consultant.email})
        self.assertEqual(self.http(self.b_consultant).get(url).status_code, 200)
        User.objects.filter(pk=self.b_consultant.pk).update(manager=self.a_consultant)
        self.assertEqual(self.http(self.a_consultant).get(url).status_code, 200)

    def test_profile_hides_stats_from_people_who_cant_see_the_schedule(self):
        resp = self.http(self.a_consultant).get(reverse("user_profile", kwargs={"email": self.b_consultant.email}))
        self.assertNotIn("stats", resp.context)
        self.assertNotContains(resp, reverse("user_feedback_summary", kwargs={"email": self.b_consultant.email}))


class UnitPermissionMatrix(AccessMatrixBase):
    def test_leaver_cant_create_jobs_in_their_old_unit(self):
        from jobtracker.forms import JobDetailsSectionForm, JobForm

        sales = _role("Sales")
        m = OrganisationalUnitMember.objects.get(unit=self.alpha, member=self.a_consultant)
        m.roles.add(sales)
        m.left_date = timezone.now().date()
        m.save()
        leaver = User.objects.get(pk=self.a_consultant.pk)
        self.assertNotIn(self.alpha, JobForm(user=leaver).fields["unit"].queryset)
        # Nor move a job into it.
        section = JobDetailsSectionForm(instance=self.job_a, user=leaver)
        self.assertNotIn(self.alpha, section.fields["unit"].queryset)

    def test_current_member_can_create_jobs_in_their_unit(self):
        from jobtracker.forms import JobForm

        m = OrganisationalUnitMember.objects.get(unit=self.alpha, member=self.a_consultant)
        m.roles.add(_role("Sales"))
        form = JobForm(user=User.objects.get(pk=self.a_consultant.pk))
        self.assertIn(self.alpha, form.fields["unit"].queryset)

    def _fresh(self, user):
        return User.objects.get(pk=user.pk)  # guardian caches perms per instance

    def test_deleting_a_membership_revokes_its_permissions(self):
        self.assertTrue(self._fresh(self.a_scheduler).has_perm("can_schedule_job", self.alpha))
        OrganisationalUnitMember.objects.filter(unit=self.alpha, member=self.a_scheduler).delete()
        self.assertFalse(self._fresh(self.a_scheduler).has_perm("can_schedule_job", self.alpha))

    def test_role_changes_resync_however_theyre_made(self):
        m = OrganisationalUnitMember.objects.get(unit=self.alpha, member=self.a_consultant)
        m.roles.add(_role("Scheduler"))  # no explicit sync_permissions call
        self.assertTrue(self._fresh(self.a_consultant).has_perm("can_schedule_job", self.alpha))
        m.roles.clear()
        self.assertFalse(self._fresh(self.a_consultant).has_perm("can_schedule_job", self.alpha))
        # From the role's side too.
        scheduler = _role("Scheduler")
        scheduler.organisationalunitmember_set.add(m)
        self.assertTrue(self._fresh(self.a_consultant).has_perm("can_schedule_job", self.alpha))
        scheduler.organisationalunitmember_set.remove(m)
        self.assertFalse(self._fresh(self.a_consultant).has_perm("can_schedule_job", self.alpha))

    def test_full_sync_revokes_permissions_without_a_membership(self):
        from guardian.shortcuts import assign_perm

        # A stray grant (e.g. left by a membership deleted before the signal existed).
        assign_perm("can_schedule_job", self.b_consultant, self.alpha)
        self.assertTrue(self._fresh(self.b_consultant).has_perm("can_schedule_job", self.alpha))
        self.alpha.sync_permissions()
        self.assertFalse(self._fresh(self.b_consultant).has_perm("can_schedule_job", self.alpha))

    def test_removing_a_lead_removes_the_management_rights_it_gave(self):
        manager = OrganisationalUnitRole.objects.filter(manage_role=True).first() or _role("Manager")
        if not manager.manage_role:
            manager.manage_role = True
            manager.save()
        self.alpha.leads.add(self.a_consultant)
        self.assertTrue(self._fresh(self.a_consultant).has_perm("manage_members", self.alpha))
        self.alpha.leads.remove(self.a_consultant)
        self.assertFalse(self._fresh(self.a_consultant).has_perm("manage_members", self.alpha))
        m = OrganisationalUnitMember.objects.get(unit=self.alpha, member=self.a_consultant)
        self.assertFalse(m.roles.filter(manage_role=True).exists())
        # ...and via clear().
        self.alpha.leads.add(self.a_consultant)
        self.alpha.leads.clear()
        self.assertFalse(self._fresh(self.a_consultant).has_perm("manage_members", self.alpha))

    def _tqa(self):
        u = User.objects.create_user(email="a.tqa@test.com", password="pw12345")
        m = OrganisationalUnitMember.objects.create(unit=self.alpha, member=u)
        m.roles.add(_role("Tech QA'er"))
        return User.objects.get(pk=u.pk)

    def test_unit_partials_load_for_roles_without_view_organisationalunit(self):
        client = self.http(self._tqa())
        for name in ("orgunit_stats_partial", "orgunit_header_stats_partial",
                     "orgunit_jobs_partial", "orgunit_board_partial"):
            resp = client.get(reverse(name, kwargs={"slug": self.alpha.slug}))
            self.assertEqual(resp.status_code, 200, name)

    def test_unit_partials_refused_to_other_units(self):
        client = self.http(self.b_consultant)
        for name in ("orgunit_stats_partial", "orgunit_header_stats_partial",
                     "orgunit_jobs_partial", "orgunit_board_partial"):
            resp = client.get(reverse(name, kwargs={"slug": self.alpha.slug}))
            self.assertEqual(resp.status_code, 403, name)

    def test_unit_jobs_need_can_view_jobs(self):
        # A Scheduler sees the unit's stats (its people) but not its job list.
        client = self.http(self.a_scheduler)
        self.assertEqual(client.get(reverse("orgunit_stats_partial", kwargs={"slug": self.alpha.slug})).status_code, 200)
        self.assertEqual(client.get(reverse("orgunit_jobs_partial", kwargs={"slug": self.alpha.slug})).status_code, 403)

    def test_unit_revenue_needs_loaded_costs(self):
        url = reverse("orgunit_stats_partial", kwargs={"slug": self.alpha.slug})
        resp = self.http(self.a_consultant).get(url)  # can_view_jobs, no loaded costs
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(resp.context["can_view_financials"])
        self.assertNotIn("revenue", json.loads(resp.content)["stats_json"].lower())
        m = OrganisationalUnitMember.objects.get(unit=self.alpha, member=self.a_consultant)
        m.roles.add(_role("Manager"))
        resp = self.http(User.objects.get(pk=self.a_consultant.pk)).get(url)
        self.assertTrue(resp.context["can_view_financials"])

    def test_unit_sales_can_assign_a_framework_to_their_units_jobs(self):
        m = OrganisationalUnitMember.objects.get(unit=self.alpha, member=self.a_consultant)
        m.roles.add(_role("Sales"))
        client = self.http(User.objects.get(pk=self.a_consultant.pk))
        url = reverse("assign_job_framework", kwargs={"slug": self.job_a.slug})
        self.assertEqual(client.get(url).status_code, 200)
        # ...not another unit's.
        url = reverse("assign_job_framework", kwargs={"slug": self.job_b.slug})
        self.assertEqual(client.get(url).status_code, 403)

    def test_no_global_role_grants_unit_member_management(self):
        from chaotica_utils.enums import GlobalRoles

        for role, perms in GlobalRoles.PERMISSIONS:
            self.assertNotIn("jobtracker.manage_members", perms, role)
            self.assertNotIn("jobtracker.can_manage_framework_job", perms, role)

    def test_unit_check_without_an_object_ignores_global_grants(self):
        from django.contrib.auth.models import Permission
        from jobtracker.utils import user_has_unit_perms

        outsider = User.objects.create_user(email="outsider@test.com", password="pw12345")
        outsider.user_permissions.add(
            Permission.objects.get(codename="can_schedule_job", content_type__app_label="jobtracker")
        )
        outsider = User.objects.get(pk=outsider.pk)
        self.assertTrue(outsider.has_perm("jobtracker.can_schedule_job"))
        self.assertFalse(user_has_unit_perms(outsider, "jobtracker.can_schedule_job"))
        self.assertTrue(user_has_unit_perms(outsider, "jobtracker.can_schedule_job", accept_global_perms=True))
        self.assertTrue(user_has_unit_perms(self.a_scheduler, "jobtracker.can_schedule_job"))
        self.assertTrue(user_has_unit_perms(User.objects.get(pk=self.root.pk), "jobtracker.can_schedule_job"))
