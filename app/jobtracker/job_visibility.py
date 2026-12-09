"""Who may see a job (and its phases): the one rule (P6 of
docs/planning/unit_silos.md).

A signed-in user sees a job when any of these hold:

- they're a superuser;
- they hold ``can_view_jobs`` on the job's unit (a unit role; a *global*
  grant doesn't count - no role sees across units, D5);
- ``view_job`` was granted on the job itself (``can_view_jobs`` is a unit
  permission);
- they're on the job's team (``Job.team()``: booked on it, a phase role, a
  scoper, the scope signer-off, its creator or (deputy) account manager) -
  the guest rule (D9).

:func:`can_view_job` answers it for one job (the job / phase pages, the
policy's ``job.view``); :func:`visible_jobs` / :func:`visible_phases` apply
the same rule to querysets (lists, autocompletes, search, the API). Keep the
two in step: ``JobVisibilityTests`` checks every clause both ways.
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
    return Q(unit__in=units) | Q(pk__in=granted.values("pk")) | job_team_q(user)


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
    from .models import Phase

    qs = Phase.objects.all() if queryset is None else queryset
    return qs.filter(job__in=visible_jobs(user).values("pk")).exclude(
        status=PhaseStatuses.DELETED
    )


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
        return True
    return JobGuestPermissions.permits(user, job, [VIEW_JOBS])
