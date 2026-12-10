"""Who can see a job or phase, and why (``policy.explain``; the Visibility
page, Phase 8 of docs/planning/unit_silos.md).

Computed from the same rules the app enforces (:mod:`jobtracker.job_visibility`
for opening the job, the scheduler's people rule plus :mod:`jobtracker.silo`
for its bookings' details), so it can be used as an audit and is checked
against them by tests.
"""

from collections import OrderedDict

from django.contrib.auth.models import Permission
from django.db.models import Q
from guardian.shortcuts import get_users_with_perms

from chaotica_utils.models import User

from .job_visibility import VIEW_JOB_OBJECT
from .silo import (
    VIEW_ALL_SILOS,
    sharing_units,
    silos_enabled,
    unit_silo_key,
    user_silo_keys,
)

VIEW_USERS_SCHEDULE = "view_users_schedule"


class _Rows:
    def __init__(self):
        self.rows = OrderedDict()

    def add(self, user, section, reason):
        row = self.rows.setdefault(
            user.pk, {"user": user, "job_access": [], "booking_details": []}
        )
        if reason not in row[section]:
            row[section].append(reason)

    def result(self):
        rows = list(self.rows.values())
        rows.sort(key=lambda r: (not r["job_access"], str(r["user"]).lower()))
        return rows


def _team_reasons(job):
    """``{user_pk: [reason, ...]}`` for the job's team (``Job.team()``)."""
    from .models import TimeSlot

    reasons = {}

    def add(pk, reason):
        if pk:
            reasons.setdefault(pk, [])
            if reason not in reasons[pk]:
                reasons[pk].append(reason)

    phases = job.phases.all()
    for row in TimeSlot.objects.filter(phase__job=job).values(
        "user_id", "phase__title", "phase__phase_id"
    ).distinct():
        add(row["user_id"], "Booked on phase {}".format(row["phase__phase_id"] or row["phase__title"]))
    for p in phases:
        label = p.phase_id or p.title
        add(p.project_lead_id, "Project lead on {}".format(label))
        add(p.report_author_id, "Report author on {}".format(label))
        add(p.techqa_by_id, "Tech QA on {}".format(label))
        add(p.presqa_by_id, "Pres QA on {}".format(label))
    add(job.created_by_id, "Created the job")
    add(job.account_manager_id, "Account manager")
    add(job.dep_account_manager_id, "Deputy account manager")
    for pk in job.scoped_by.values_list("pk", flat=True):
        add(pk, "Scoped the job")
    add(job.scoped_signed_off_by_id, "Signed off the scope")
    return reasons


def _role_names(unit, user_pks):
    """``{user_pk: "Role, Role"}`` for current members of ``unit``."""
    from .models import OrganisationalUnitMember

    names = {}
    for m in OrganisationalUnitMember.objects.filter(
        unit=unit, member_id__in=user_pks, left_date__isnull=True
    ).prefetch_related("roles"):
        names[m.member_id] = ", ".join(r.name for r in m.roles.all()) or "member"
    return names


def explain(obj):
    """``[{"user", "job_access": [reason], "booking_details": [reason]}]``
    for a Job or Phase: who may open it (and why), and who - without opening
    it - sees what its bookings are on their schedulers (and why). People
    with neither aren't listed. Job openers come first."""
    from .models import Job, OrganisationalUnitMember

    job = obj if isinstance(obj, Job) else obj.job
    rows = _Rows()

    # -- who may open the job ---------------------------------------------
    for su in User.objects.filter(is_superuser=True, is_active=True):
        rows.add(su, "job_access", "Superuser")
    if job.unit_id:
        holders = [
            u
            for u in get_users_with_perms(
                job.unit, with_group_users=False, only_with_perms_in=["can_view_jobs"]
            )
            if u.is_active
        ]
        roles = _role_names(job.unit, [u.pk for u in holders])
        for u in holders:
            rows.add(
                u,
                "job_access",
                "{} in {}".format(roles.get(u.pk, "Permission"), job.unit),
            )
    for u in get_users_with_perms(
        job, with_group_users=False, only_with_perms_in=[VIEW_JOB_OBJECT.split(".")[1]]
    ):
        if u.is_active:
            rows.add(u, "job_access", "Given access to this job")
    team = _team_reasons(job)
    for u in User.objects.filter(pk__in=team, is_active=True):
        for reason in team[u.pk]:
            # Lower-case only the first letter: a phase title keeps its case.
            rows.add(u, "job_access", "Guest ({})".format(reason[:1].lower() + reason[1:]))

    # Keep only what's actually enforced: a unit role doesn't open a
    # restricted client's job for the uninvolved, and a guest only reaches
    # their own phases (D12, D13).
    from .job_visibility import can_view_job, can_view_phase

    phase = obj if obj is not job else None
    for row in rows.rows.values():
        if not row["job_access"]:
            continue
        allowed = (
            can_view_phase(row["user"], phase) if phase is not None
            else can_view_job(row["user"], job)
        )
        if not allowed:
            row["job_access"] = []

    # -- who sees its bookings' details without opening it ----------------
    phases = job.phases.all() if phase is None else job.phases.filter(pk=phase.pk)
    booked = set(
        phases.filter(timeslots__isnull=False).values_list("timeslots__user_id", flat=True)
    )
    booked.discard(None)
    if booked:
        key = unit_silo_key(job.unit)
        restricted = bool(job.client_id and job.client.is_restricted)
        enforce = silos_enabled()
        cross = set()
        if enforce:
            perm = Permission.objects.filter(
                codename=VIEW_ALL_SILOS.split(".")[1], content_type__app_label="jobtracker"
            ).first()
            if perm:
                cross = set(
                    User.objects.filter(
                        Q(user_permissions=perm) | Q(groups__permissions=perm)
                    ).values_list("pk", flat=True)
                )
        holders_keys = {}

        def silo_ok(viewer):
            if not enforce:
                return True
            if restricted:
                return False
            if viewer.pk in cross:
                return True
            if viewer.pk not in holders_keys:
                holders_keys[viewer.pk] = user_silo_keys(viewer)
            return key in holders_keys[viewer.pk]

        people = {u.pk: u for u in User.objects.filter(pk__in=booked)}
        # Unit schedule viewers of each booked person's current units (and of
        # the units sharing schedules with them across a category).
        from .models import OrganisationalUnit

        for m in OrganisationalUnitMember.objects.filter(
            member_id__in=booked, left_date__isnull=True
        ).select_related("unit"):
            via = [(m.unit, "")]
            via += [
                (u, " shared across the category")
                for u in OrganisationalUnit.objects.filter(pk__in=sharing_units({m.unit.pk}))
            ]
            for unit, how in via:
                for viewer in get_users_with_perms(
                    unit, with_group_users=False, only_with_perms_in=[VIEW_USERS_SCHEDULE]
                ):
                    if not viewer.is_active or (
                        viewer.pk in rows.rows and rows.rows[viewer.pk]["job_access"]
                    ):
                        continue
                    if silo_ok(viewer):
                        rows.add(
                            viewer,
                            "booking_details",
                            "Sees {}'s schedule (member schedules in {}{})".format(
                                people[m.member_id], unit, how
                            ),
                        )
        # Site-wide schedule viewers (a global role with view_users_schedule).
        perm = Permission.objects.filter(
            codename=VIEW_USERS_SCHEDULE, content_type__app_label="jobtracker"
        ).first()
        if perm:
            for viewer in User.objects.filter(
                Q(user_permissions=perm) | Q(groups__permissions=perm), is_active=True
            ).distinct():
                if viewer.pk in rows.rows and rows.rows[viewer.pk]["job_access"]:
                    continue
                if silo_ok(viewer):
                    rows.add(viewer, "booking_details", "Sees everyone's schedule (global role)")
    return [r for r in rows.result() if r["job_access"] or r["booking_details"]]
