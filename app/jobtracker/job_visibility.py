"""Who may see a job (and its phases): the one rule (P6 of
docs/planning/unit_silos.md).

A signed-in user sees a job when any of these hold:

- they're a superuser;
- they hold ``can_view_jobs`` on the job's unit (a unit role; a *global*
  grant doesn't count - no role sees across units, D5) - except, with unit
  silos on, on a **restricted client**'s job, which needs involvement with
  the client (D12: :func:`jobtracker.silo.involved_client_ids`);
- ``view_job`` was granted on the job itself (``can_view_jobs`` is a unit
  permission);
- they're on the job's team (``Job.team()``: booked on it, a phase role, a
  scoper, the scope signer-off, its creator or (deputy) account manager) -
  the guest rule (D9).

:func:`can_view_job` answers it for one job (the job / phase pages, the
policy's ``job.view``); :func:`visible_jobs` / :func:`visible_phases` apply
the same rule to querysets (lists, autocompletes, search, the API). Keep the
two in step: ``JobVisibilityTests`` checks every clause both ways.

Phases (D13): with unit silos on, someone who is only on a job's team
through one of its phases (booked on it, or its lead / author / QA) - a
*guest* - sees just those phases (:func:`can_view_phase`). The job's other
phases are listed masked. Job-level roles (creator, (deputy) account
manager, scoper, scope signer-off) see every phase.
"""

from django.db.models import Q
from guardian.shortcuts import get_objects_for_user

VIEW_JOBS = "jobtracker.can_view_jobs"
VIEW_JOB_OBJECT = "jobtracker.view_job"


def job_team_q(user):
    """Jobs whose team (``Job.team()``) includes ``user``, as a ``Q``."""
    from .selectors.involvement import job_involvement_q

    return job_involvement_q(user) | Q(created_by=user) | Q(scoped_signed_off_by=user)


def _visible_q(user):
    from .models import Job, OrganisationalUnit

    units = get_objects_for_user(
        user, VIEW_JOBS, klass=OrganisationalUnit, accept_global_perms=False
    )
    granted = get_objects_for_user(
        user, VIEW_JOB_OBJECT, klass=Job, accept_global_perms=False
    )
    by_unit = Q(unit__in=units)
    from .silo import involved_client_ids, restricted_clients_apply

    if restricted_clients_apply(user):
        by_unit &= (
            Q(client__isnull=True)
            | Q(client__is_restricted=False)
            | Q(client_id__in=involved_client_ids(user))
        )
    return by_unit | Q(pk__in=granted.values("pk")) | job_team_q(user)


def visible_jobs(user, queryset=None, include_deleted=False):
    """``queryset`` (default all jobs) narrowed to the jobs ``user`` may see.
    Deleted jobs are left out unless ``include_deleted``."""
    from .enums import JobStatuses
    from .models import Job

    qs = Job.objects.all() if queryset is None else queryset
    if not user or not user.is_authenticated:
        return qs.none()
    if not (user.is_superuser and user.is_active):
        # Resolved as a pk subquery: the team clause's Exists() refer to the
        # job's pk, which mustn't be rebased onto the caller's queryset.
        qs = qs.filter(pk__in=Job.objects.filter(_visible_q(user)).values("pk"))
    if not include_deleted:
        qs = qs.exclude(status=JobStatuses.DELETED)
    return qs


def visible_phases(user, queryset=None):
    """``queryset`` (default all phases) narrowed to the phases on jobs
    ``user`` may see; deleted phases and phases of deleted jobs are left out."""
    from .enums import PhaseStatuses
    from .models import Job, Phase

    qs = Phase.objects.all() if queryset is None else queryset
    qs = qs.filter(job__in=visible_jobs(user).values("pk")).exclude(
        status=PhaseStatuses.DELETED
    )
    if (
        guests_limited_to_their_phases()
        and user.is_authenticated
        and not (user.is_superuser and user.is_active)
    ):
        # Guests: only the phases they're on (D13).
        from .selectors.involvement import phase_involvement_q

        whole = Job.objects.filter(_whole_job_q(user)).values("pk")
        qs = qs.filter(Q(job__in=whole) | phase_involvement_q(user))
    return qs


def can_view_job(user, job):
    """Whether ``user`` may see ``job`` (whatever its status)."""
    from .enums import JobGuestPermissions

    if not user or not user.is_authenticated or job is None:
        return False
    if user.is_superuser and user.is_active:
        return True
    if user.has_perm(VIEW_JOB_OBJECT, job):
        return True
    if job.unit_id and user.has_perm(VIEW_JOBS, job.unit):
        from .silo import can_see_client

        if can_see_client(user, job.client if job.client_id else None):
            return True
    return JobGuestPermissions.permits(user, job, [VIEW_JOBS])


# -- phases (D13) -------------------------------------------------------------


def guests_limited_to_their_phases():
    from .silo import silos_enabled

    return silos_enabled()


def job_level_team_q(user):
    """Jobs ``user`` holds a job-level role on (sees every phase)."""
    from django.db.models import Exists, OuterRef

    from .models import Job

    return (
        Q(created_by=user)
        | Q(account_manager=user)
        | Q(dep_account_manager=user)
        | Q(scoped_signed_off_by=user)
        | Q(Exists(Job.scoped_by.through.objects.filter(job_id=OuterRef("pk"), user_id=user.pk)))
    )


def _whole_job_q(user):
    """Jobs whose every phase ``user`` may see."""
    from .models import Job, OrganisationalUnit

    units = get_objects_for_user(
        user, VIEW_JOBS, klass=OrganisationalUnit, accept_global_perms=False
    )
    by_unit = Q(unit__in=units)
    from .silo import involved_client_ids, restricted_clients_apply

    if restricted_clients_apply(user):
        by_unit &= (
            Q(client__isnull=True)
            | Q(client__is_restricted=False)
            | Q(client_id__in=involved_client_ids(user))
        )
    granted = get_objects_for_user(user, VIEW_JOB_OBJECT, klass=Job, accept_global_perms=False)
    return by_unit | Q(pk__in=granted.values("pk")) | job_level_team_q(user)


def sees_whole_job(user, job):
    """Whether ``user`` sees all of ``job``'s phases (not just their own)."""
    from .models import Job

    if not user or not user.is_authenticated or job is None:
        return False
    if user.is_superuser and user.is_active:
        return True
    if not guests_limited_to_their_phases():
        return can_view_job(user, job)
    return Job.objects.filter(_whole_job_q(user), pk=job.pk).exists()


def _on_phase(user, phase):
    from .models import TimeSlot

    if user.pk in (
        phase.project_lead_id,
        phase.report_author_id,
        phase.techqa_by_id,
        phase.presqa_by_id,
    ):
        return True
    return TimeSlot.objects.filter(phase=phase, user=user).exists()


def can_view_phase(user, phase):
    """Whether ``user`` may see ``phase``: they can see its job and, if
    they're only a guest on it, they're on this phase."""
    if not can_view_job(user, phase.job):
        return False
    if not guests_limited_to_their_phases():
        return True
    return sees_whole_job(user, phase.job) or _on_phase(user, phase)


def hidden_by_restricted_client(user, job):
    """A unit role doesn't open a restricted client's job for someone not
    involved with the client (D12). ``True`` when that's the case."""
    from .silo import can_see_client

    if job is None or not job.client_id:
        return False
    if can_see_client(user, job.client):
        return False
    # A direct grant on the job is involvement enough (as in the lists).
    return not user.has_perm(VIEW_JOB_OBJECT, job)


def guest_reaches_phase(user, job, phase, whole_job_needed=False):
    """For the guest fallback: a guest only reaches the phases they're on
    (D13); job-level roles reach them all. ``whole_job_needed``: the request
    covers every phase (e.g. the job's schedule or its exports), so only
    someone who sees the whole job may."""
    if not guests_limited_to_their_phases():
        return True
    if phase is None:
        return not whole_job_needed or sees_whole_job(user, job)
    return sees_whole_job(user, job) or _on_phase(user, phase)


def can_use_job_list(user):
    """Whether ``user`` gets the job list: any site role, or a current unit
    membership (a lead or member with no site role still sees their unit's
    jobs - the list itself is :func:`visible_jobs`)."""
    if not user or not user.is_authenticated:
        return False
    if user.is_superuser or user.groups.exists():
        return True
    return user.unit_memberships.filter(left_date__isnull=True).exists()
