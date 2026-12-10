"""Policy facade: one place that answers "may this user …?" for the API.

Every rule delegates to the code the UI already uses (guardian unit perms, the
``*_or_403`` decorators' cascade, the model managers, ``utils`` helpers), so
the API and the templates cannot disagree. A :class:`PolicyContext` is built
once per request and memoises the per-permission unit lookups that dashboard,
alarms and entropy otherwise repeat.

This is the seam for a future policy decision point (Lambda #58): callers ask
``policy.can(action, obj)`` / ``policy.scope(action, qs)``, never guardian.
"""

from django.db.models import Q
from django.utils.functional import cached_property
from guardian.shortcuts import get_objects_for_user


def _codename(perm):
    return perm.rsplit(".", 1)[-1]


class PolicyContext:
    def __init__(self, user):
        self.user = user
        self._unit_qs = {}
        self._unit_ids = {}
        self._bools = {}

    # -- unit permission memo ------------------------------------------------

    def units(self, perm):
        """Units on which the user holds ``perm`` (unevaluated queryset)."""
        from .models import OrganisationalUnit

        key = _codename(perm)
        if key not in self._unit_qs:
            self._unit_qs[key] = get_objects_for_user(
                self.user, perm, klass=OrganisationalUnit
            )
        return self._unit_qs[key]

    def unit_ids(self, perm):
        key = _codename(perm)
        if key not in self._unit_ids:
            self._unit_ids[key] = frozenset(
                self.units(perm).values_list("pk", flat=True)
            )
        return self._unit_ids[key]

    def has_any_unit_perm(self, perm):
        return bool(self.unit_ids(perm))

    @cached_property
    def member_unit_ids(self):
        from .models import OrganisationalUnit

        return frozenset(
            OrganisationalUnit.objects.filter(
                members__member=self.user, members__left_date__isnull=True
            ).values_list("pk", flat=True)
        )

    def _memo(self, key, fn):
        if key not in self._bools:
            self._bools[key] = fn()
        return self._bools[key]

    # -- object checks -------------------------------------------------------

    def job_perm(self, perm, obj):
        """The ``job_permission_required_or_403`` test: unit/object perm, else
        the job team's guest perms."""
        from .enums import JobGuestPermissions
        from .models import Job, Phase
        from .utils import user_has_unit_perms

        from .job_visibility import hidden_by_restricted_client

        if not self.user.is_authenticated:
            return False
        job = (
            obj if isinstance(obj, Job) else obj.job if isinstance(obj, Phase) else None
        )
        if user_has_unit_perms(self.user, [perm], obj=obj):
            return not hidden_by_restricted_client(self.user, job)
        phase = obj if isinstance(obj, Phase) else None
        return job is not None and JobGuestPermissions.permits(
            self.user, job, [perm], phase=phase
        )

    def can(self, action, obj=None):
        try:
            rule = _CAN[action]
        except KeyError:
            raise KeyError(f"Unknown policy action {action!r}")
        return bool(rule(self, obj))

    def scope(self, action, queryset):
        try:
            rule = _SCOPE[action]
        except KeyError:
            raise KeyError(f"Unknown policy scope {action!r}")
        return rule(self, queryset)

    # -- capability blocks ---------------------------------------------------

    def global_capabilities(self):
        from chaotica_utils.audit import user_is_global_admin

        u = self.user
        return {
            "can_scope": self.has_any_unit_perm("jobtracker.can_scope_jobs"),
            "can_signoff_scopes": self.has_any_unit_perm(
                "jobtracker.can_signoff_scopes"
            ),
            "can_tqa": self.has_any_unit_perm("jobtracker.can_tqa_jobs"),
            "can_pqa": self.has_any_unit_perm("jobtracker.can_pqa_jobs"),
            "can_deliver": self.has_any_unit_perm("jobtracker.can_deliver_job"),
            "can_schedule": self.has_any_unit_perm("jobtracker.can_schedule_job"),
            "can_view_loaded_costs": u.is_superuser
            or u.has_perm("jobtracker.can_view_loaded_costs")
            or self.has_any_unit_perm("jobtracker.can_view_loaded_costs"),
            "is_people_manager": self._memo("pm", u.is_people_manager),
            "is_global_admin": self._memo("ga", lambda: user_is_global_admin(u)),
            "can_manage_users": u.has_perm("chaotica_utils.manage_user"),
        }

    def explain(self, obj):
        """Who can see ``obj`` (a Job / Phase) and why - see
        :func:`jobtracker.explain.explain`."""
        from .explain import explain

        return explain(obj)

    def capabilities(self, obj):
        from .models import Job, Phase

        if isinstance(obj, Job):
            return {
                "can_update": self.can("job.update", obj),
                "can_view_schedule": self.can("job.view_schedule", obj),
                "can_view_loaded_costs": self.can("job.view_loaded_costs", obj),
            }
        if isinstance(obj, Phase):
            return {
                "can_update": self.can("phase.update", obj),
                "can_view_schedule": self.can("phase.view_schedule", obj),
            }
        return {}


# ---------------------------------------------------------------------------
# Object rules: (policy, obj) -> bool
# ---------------------------------------------------------------------------


def _can_view_job(p, job):
    from .utils import can_view_job

    return can_view_job(p.user, job)


def _can_view_phase(p, phase):
    from .job_visibility import can_view_phase

    return can_view_phase(p.user, phase)


def _can_view_job_schedule(p, job, phase=None):
    from .utils import can_view_job_schedule

    return can_view_job_schedule(p.user, job, phase)


def _can_view_loaded_costs(p, job):
    u = p.user
    if u.is_superuser:
        return True
    return bool(job.unit_id) and u.has_perm(
        "jobtracker.can_view_loaded_costs", job.unit
    )


def _can_see_client(p, client):
    from .silo import can_see_client

    return can_see_client(p.user, client)


def _own_or_managed(p, target):
    u = p.user
    return u.pk in (target.pk, target.manager_id, target.acting_manager_id)


def _can_view_user(p, target):
    return (
        target.pk == p.user.pk
        or p.user.has_perm("chaotica_utils.view_user")
        or p.user.has_perm("chaotica_utils.view_user", target)
    )


_CAN = {
    "job.view": _can_view_job,
    "job.update": lambda p, job: p.job_perm("jobtracker.can_update_job", job),
    "job.view_schedule": _can_view_job_schedule,
    "phase.view_schedule": lambda p, phase: _can_view_job_schedule(p, phase.job, phase),
    "job.view_loaded_costs": _can_view_loaded_costs,
    "phase.view": lambda p, phase: _can_view_phase(p, phase),
    "phase.update": lambda p, phase: p.job_perm("jobtracker.can_update_job", phase),
    "user.view": _can_view_user,
    "client.view": lambda p, client: (
        p.user.has_perm("jobtracker.view_client")
        or p.user.has_perm("jobtracker.view_client", client)
    )
    and _can_see_client(p, client),
    "project.view": lambda p, project: _scope_projects(
        p, type(project).objects.filter(pk=project.pk)
    ).exists(),
    # The profile page: any user holding a global role (UserDetailView).
    "user.view_profile": lambda p, target: p.user.is_superuser
    or p.user.groups.exists(),
    # Competency data: yourself, your (acting) manager, or the global perm —
    # the same rule as /user-skills/ and /qualification-records/.
    "user.view_skills": lambda p, target: _own_or_managed(p, target)
    or p.user.has_perm("jobtracker.view_users_skill"),
    "user.view_qualifications": lambda p, target: _own_or_managed(p, target)
    or p.user.has_perm("jobtracker.view_users_qualifications"),
}


# ---------------------------------------------------------------------------
# Queryset rules: (policy, queryset) -> queryset
# Moved from the v1 viewsets' scope_queryset; each mirrors its UI list view.
# ---------------------------------------------------------------------------


def _scope_jobs(p, qs):
    # The job pages' rule (jobtracker.job_visibility), any status but deleted.
    from .job_visibility import visible_jobs

    return visible_jobs(p.user, qs)


def _scope_phases(p, qs):
    from .job_visibility import visible_phases

    return visible_phases(p.user, qs)


def closed_silo_unit_ids(user):
    """Units in a silo ``user`` doesn't hold (empty with silos off, for
    superusers and for holders of ``view_all_silos``)."""
    from .models import OrganisationalUnit
    from .silo import SiloViewer

    viewer = SiloViewer(user)
    if not viewer.enabled or viewer.is_superuser or viewer.cross_silo:
        return set()
    return {
        u.pk
        for u in OrganisationalUnit.objects.select_related("category")
        if not viewer.key_ok(viewer.unit_key(u))
    }


def _scope_projects(p, qs):
    # view_project model perm (global or per object, as ProjectListView) plus
    # the team-membership bypass.
    from .models import Project

    ids = set(
        get_objects_for_user(
            p.user, "jobtracker.view_project", klass=Project
        ).values_list("pk", flat=True)
    )
    team = set(Project.objects.projects_for_user(p.user).values_list("pk", flat=True))
    from .silo import restricted_clients_apply, visible_clients

    if restricted_clients_apply(p.user):
        # A restricted client's projects only for its involved people (and
        # the project's own team).
        from .models import Client

        hidden = Client.all_objects.exclude(
            pk__in=visible_clients(p.user, Client.all_objects.all()).values("pk")
        )
        ids -= set(
            Project.objects.filter(client__in=hidden).values_list("pk", flat=True)
        )
    closed = closed_silo_unit_ids(p.user)
    if closed:
        # Another silo's projects aren't listed or opened (their bookings are
        # Busy to this viewer), unless they're on the project's team.
        ids -= set(
            Project.objects.filter(unit_id__in=closed).values_list("pk", flat=True)
        )
    ids.update(team)
    return qs.filter(pk__in=ids)


def _scope_by_model_perm(perm, klass_path):
    def rule(p, qs):
        from django.apps import apps

        klass = apps.get_model(klass_path)
        allowed = get_objects_for_user(p.user, perm, klass=klass)
        return qs.filter(pk__in=allowed.values_list("pk", flat=True))

    return rule


def _scope_clients(p, qs):
    # view_client (global or per object), less the restricted clients the
    # user isn't involved with (D7 / D12).
    from .silo import visible_clients

    qs = _scope_by_model_perm("jobtracker.view_client", "jobtracker.Client")(p, qs)
    return visible_clients(p.user, qs)


def _scope_client_owned(perm, klass_path, client_field):
    """A model perm scope, less records of restricted clients the user
    isn't involved with."""
    by_perm = _scope_by_model_perm(perm, klass_path)

    def rule(p, qs):
        from .models import Client
        from .silo import visible_clients

        qs = by_perm(p, qs)
        hidden = Client.all_objects.exclude(
            pk__in=visible_clients(p.user, Client.all_objects.all()).values("pk")
        ).values("pk")
        return qs.exclude(**{client_field + "__in": hidden})

    return rule


def _scope_users(p, qs):
    from chaotica_utils.models import User

    # view_user holders, plus yourself and your (acting) reports — the people
    # the dashboard's My Team tab shows a manager.
    allowed = get_objects_for_user(p.user, "chaotica_utils.view_user", klass=User)
    u = p.user
    return qs.filter(
        Q(pk__in=allowed.values_list("pk", flat=True))
        | Q(pk=u.pk)
        | Q(manager=u)
        | Q(acting_manager=u)
    )


def _scope_timeslots(p, qs):
    # Same visibility as the scheduler: view_users_schedule on a unit the
    # person is a current member of (or is deactivated in), plus own slots.
    from .utils import viewable_schedule_user_pks

    return qs.filter(user_id__in=viewable_schedule_user_pks(p.user))


def _scope_leave(p, qs):
    # The manage_leave visibility clause.
    # (A subquery, not a membership join: the join needed DISTINCT over every
    # column, a temp-table scan of all leave.)
    from .models import OrganisationalUnitMember

    # Current members of units where the user can view or approve leave (a
    # unit Manager decides leave there, so must see it), as Manage Leave does.
    u = p.user
    unit_ids = p.unit_ids("can_view_all_leave_requests") | p.unit_ids("can_approve_leave_requests")
    members = OrganisationalUnitMember.objects.filter(
        unit_id__in=unit_ids, left_date__isnull=True
    ).values("member")
    from chaotica_utils.models.leave import leave_routed_requester_ids

    return qs.filter(
        Q(user__in=members)
        | Q(user__manager=u)
        | Q(user__acting_manager=u)
        | Q(user=u)
        # Manager-less people whose requests are routed to this user.
        | Q(user_id__in=leave_routed_requester_ids(u))
    )


def _scope_billing_codes(p, qs):
    # Same reachability as the UI list: client-less/internal codes plus codes
    # whose client has a job in a unit the user can view jobs in.
    from .models import BillingCode

    reachable = BillingCode.objects.for_user(p.user).values_list("pk", flat=True)
    return qs.filter(pk__in=reachable)


def _scope_own_or_managed(global_perm):
    def rule(p, qs):
        u = p.user
        if u.has_perm(global_perm):
            return qs
        return qs.filter(
            Q(user=u) | Q(user__manager=u) | Q(user__acting_manager=u)
        )

    return rule


_SCOPE = {
    "job.view": _scope_jobs,
    "phase.view": _scope_phases,
    "project.view": _scope_projects,
    "client.view": _scope_clients,
    "org_unit.view": _scope_by_model_perm(
        "jobtracker.view_organisationalunit", "jobtracker.OrganisationalUnit"
    ),
    "skill.view": _scope_by_model_perm("jobtracker.view_skill", "jobtracker.Skill"),
    "qualification.view": _scope_by_model_perm(
        "jobtracker.view_qualification", "jobtracker.Qualification"
    ),
    "service.view": _scope_by_model_perm(
        "jobtracker.view_service", "jobtracker.Service"
    ),
    "contact.view": _scope_client_owned(
        "jobtracker.view_contact", "jobtracker.Contact", "company"
    ),
    "framework.view": _scope_client_owned(
        "jobtracker.view_frameworkagreement", "jobtracker.FrameworkAgreement", "client"
    ),
    "user.view": _scope_users,
    "timeslot.view": _scope_timeslots,
    "leave.view": _scope_leave,
    "user_skill.view": _scope_own_or_managed("jobtracker.view_users_skill"),
    "qualification_record.view": _scope_own_or_managed(
        "jobtracker.view_users_qualifications"
    ),
    "billing_code.view": _scope_billing_codes,
}
