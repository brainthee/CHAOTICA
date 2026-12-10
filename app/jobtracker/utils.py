import logging
import os
from django.conf import settings
from django.contrib.auth import REDIRECT_FIELD_NAME
from django.core.exceptions import ObjectDoesNotExist, PermissionDenied
from django.http import HttpResponseForbidden, HttpResponseNotFound
from django.shortcuts import render
from django.template import loader
from chaotica_utils.views import page_defaults
from guardian.conf import settings as guardian_settings
from .models import Job, Phase, OrganisationalUnit, TimeSlot
from .forms import SchedulerFilter
from django.http import JsonResponse, HttpResponse
from django.db.models import Q
from chaotica_utils.models import User, UserJobLevel
from guardian.shortcuts import get_objects_for_user
from .models import (
    Job,
    TimeSlot,
    UserSkill,
    Phase,
    OrganisationalUnitMember,
    OrganisationalUnitRole,
    TimeSlotComment,
    Service,
)
from .enums import UserSkillRatings, JobStatuses
import logging
from chaotica_utils.utils import clean_fullcalendar_datetime, is_ajax
from chaotica_utils.models import Holiday
from constance import config
from random import randrange


logger = logging.getLogger(__name__)
abspath = lambda *p: os.path.abspath(os.path.join(*p))


VIEW_JOB_SCHEDULE_PERM = "jobtracker.view_job_schedule"


def can_view_job_schedule(user, job, phase=None):
    """Whether ``user`` may view ``job``'s schedule (``phase``'s, when given).

    Single source of truth for the ``view_job_schedule`` object gate, shared by
    the HTTP schedule views/history/delta endpoints and the WebSocket consumer so
    the live and polled paths can't drift apart: an object grant, the unit
    role, or the job team. A global grant doesn't cross units (P8). With unit
    silos on, a guest only on some phases sees those phases' schedules, not
    the whole job's (D13); a restricted client's job needs involvement."""
    if not user or not user.is_authenticated:
        return False
    if user.is_superuser and user.is_active:
        return True
    from .job_visibility import guest_reaches_phase, hidden_by_restricted_client

    if hidden_by_restricted_client(user, job):
        return False
    if user.has_perm(VIEW_JOB_SCHEDULE_PERM, job):
        return True
    if job.unit and user.has_perm(VIEW_JOB_SCHEDULE_PERM, job.unit):
        return True
    if not job.team().filter(pk=user.pk).exists():
        return False
    return guest_reaches_phase(user, job, phase, whole_job_needed=phase is None)


def phases_visible_to(user, phases):
    """``phases`` narrowed to those on jobs ``user`` can view, with the
    relations the phase list tables render (the one job rule:
    :mod:`jobtracker.job_visibility`)."""
    from .job_visibility import visible_phases

    return visible_phases(user, phases).select_related(
        "job__client", "job__unit", "service", "project_lead", "report_author"
    )


def can_view_job(user, job):
    """Whether ``user`` may view ``job`` - see :mod:`jobtracker.job_visibility`."""
    from .job_visibility import can_view_job as _can_view_job

    return _can_view_job(user, job)


def viewable_schedule_user_pks(user):
    """Set of user PKs whose schedule ``user`` may view in the *global* scope.

    Mirrors the ``view_users_schedule`` filter the global slots view applies
    (:func:`_filter_users_on_query`) so the live/polled delta layers only ever
    hand a user slot data they could already see in the calendar. Always includes
    the user themselves.

    Excludes people who left the unit but are still active elsewhere (moved
    on); deactivated accounts stay visible so ``show_inactive_users`` still works."""
    from .silo import sharing_units

    unit_pks = set(
        get_objects_for_user(user, "jobtracker.view_users_schedule").values_list(
            "pk", flat=True
        )
    )
    # A unit sharing schedules across its category opens up the category's
    # other sharing units (with unit silos on).
    unit_pks |= sharing_units(unit_pks)
    pks = set(
        OrganisationalUnitMember.objects.filter(unit_id__in=unit_pks)
        .filter(Q(left_date__isnull=True) | Q(member__is_active=False))
        .values_list("member_id", flat=True)
    )
    if getattr(user, "pk", None):
        pks.add(user.pk)
    return pks


BUSY_LABEL = "Busy"
REDACTED_COLOUR = "#5f6878"  # 5.6:1 with white text (WCAG AA)
UNAVAILABLE_LABEL = "Unavailable"


class SlotDetailVisibility:
    """Whether ``viewer`` may see what a booking is (its phase / project /
    leave type), or only that the person is busy.

    They may when it's their own booking, when they can open the booking's
    job, or when they can see that person's schedule (the global scheduler's
    people rule) *and* the silo rule allows it (:mod:`jobtracker.silo`: with
    unit silos on, work in another silo is Busy). Everything else someone
    could learn about another person's time - clash warnings, the "other
    commitments" on a job / phase schedule - is reduced to Busy /
    Unavailable. One instance per request: it caches per job."""

    def __init__(self, viewer, jobs=None, people=None, silos=None):
        """``jobs``: job pks the caller has already cleared (e.g. the job
        whose schedule is being viewed). ``people``: extra people whose
        schedule the caller has already cleared (e.g. a manager on a
        report's profile). ``silos``: force unit silos on / off (default:
        the ``UNIT_SILOS_ENABLED`` setting)."""
        from .silo import SiloViewer

        self.viewer = viewer
        self.people = viewable_schedule_user_pks(viewer) | set(people or ())
        self.silo = SiloViewer(viewer, enabled=silos)
        self._jobs = {pk: True for pk in (jobs or ())}
        self._phases = {}
        self._phase_objs = {}
        self._job_objs = {}
        self._phase_jobs = {}
        self._projects = {}
        self._whole = {}

    def sees_person(self, user_id):
        return user_id in self.people

    def _is_own(self, user_id):
        return user_id is not None and user_id == getattr(self.viewer, "pk", None)

    def _sees_job(self, job):
        if job.pk not in self._jobs:
            self._jobs[job.pk] = can_view_job(self.viewer, job)
        return self._jobs[job.pk]

    def _job_silo_ok(self, job):
        return self.silo.key_ok(
            self.silo.unit_key(job.unit),
            restricted=bool(job.client_id and job.client.is_restricted),
        )

    def _sees_phase(self, phase):
        """The job gate, phase by phase: a guest only sees what bookings on
        their own phases are (D13)."""
        if phase.pk not in self._phases:
            from .job_visibility import (
                _on_phase,
                guests_limited_to_their_phases,
                sees_whole_job,
            )

            job = phase.job
            ok = self._sees_job(job)
            if ok and guests_limited_to_their_phases():
                # guest_reaches_phase, with the whole-job answer kept per job.
                if job.pk not in self._whole:
                    self._whole[job.pk] = sees_whole_job(self.viewer, job)
                ok = self._whole[job.pk] or _on_phase(self.viewer, phase)
            self._phases[phase.pk] = ok
        return self._phases[phase.pk]

    def prime(self, slots):
        """Settle the job and phase gates for every booking in ``slots`` in a
        few queries, instead of one check per job and per phase as
        :meth:`sees` meets them. Same answers; call before a loop."""
        from .job_visibility import (
            _whole_job_q,
            guests_limited_to_their_phases,
            visible_jobs,
        )

        phases = {}
        for slot in slots:
            if slot.phase_id and slot.phase_id not in self._phases:
                phases[slot.phase_id] = slot.phase
        if not phases:
            return
        viewer = self.viewer
        superuser = bool(viewer.is_superuser and viewer.is_active)
        todo_jobs = {p.job_id for p in phases.values()} - set(self._jobs)
        if todo_jobs:
            if superuser:
                seen = todo_jobs
            else:
                seen = set(
                    visible_jobs(
                        viewer, Job.objects.filter(pk__in=todo_jobs), include_deleted=True
                    ).values_list("pk", flat=True)
                )
            for pk in todo_jobs:
                self._jobs[pk] = pk in seen
        if superuser or not guests_limited_to_their_phases():
            for pk, phase in phases.items():
                self._phases[pk] = self._jobs[phase.job_id]
            return
        open_jobs = {p.job_id for p in phases.values() if self._jobs[p.job_id]}
        whole = set(
            Job.objects.filter(_whole_job_q(viewer), pk__in=open_jobs).values_list(
                "pk", flat=True
            )
        )
        for pk in open_jobs:
            self._whole[pk] = pk in whole
        guest_phase_ids = [
            pk for pk, p in phases.items() if p.job_id in open_jobs and p.job_id not in whole
        ]
        booked = set(
            TimeSlot.objects.filter(user=viewer, phase_id__in=guest_phase_ids).values_list(
                "phase_id", flat=True
            )
        ) if guest_phase_ids else set()
        for pk, phase in phases.items():
            ok = self._jobs[phase.job_id]
            if ok and phase.job_id not in whole:
                # A guest: only their own phases (as _on_phase).
                ok = pk in booked or viewer.pk in (
                    phase.project_lead_id,
                    phase.report_author_id,
                    phase.techqa_by_id,
                    phase.presqa_by_id,
                )
            self._phases[pk] = ok

    def sees(self, slot):
        if self._is_own(slot.user_id):
            return True
        if slot.phase_id and self._sees_phase(slot.phase):
            return True
        if slot.user_id not in self.people:
            return False
        return self.silo.work_ok(slot)

    def _job(self, job_id):
        if job_id not in self._job_objs:
            self._job_objs[job_id] = (
                Job.objects.select_related("unit__category", "client")
                .filter(pk=job_id)
                .first()
            )
        return self._job_objs[job_id]

    def sees_job_id(self, job_id):
        if job_id not in self._jobs:
            job = self._job(job_id)
            self._jobs[job_id] = job is not None and can_view_job(self.viewer, job)
        return self._jobs[job_id]

    def _phase(self, phase_id):
        if phase_id not in self._phase_objs:
            from .models import Phase

            self._phase_objs[phase_id] = (
                Phase.objects.filter(pk=phase_id)
                .select_related("job__unit__category", "job__client")
                .first()
            )
        return self._phase_objs[phase_id]

    def load_phases(self, phase_ids):
        """Fetch the jobs of ``phase_ids`` in one query (for :meth:`sees_ids`)."""
        from .models import Phase

        todo = set(phase_ids) - set(self._phase_jobs)
        for phase in Phase.objects.filter(pk__in=todo).select_related(
            "job__unit__category", "job__client"
        ):
            self._phase_jobs[phase.pk] = phase.job
            self._phase_objs[phase.pk] = phase
            self._job_objs.setdefault(phase.job.pk, phase.job)

    def sees_work_ids(self, user_id, job_id=None, project_id=None, phase_id=None):
        """:meth:`sees` from ids (a stored snapshot or a live-update row)."""
        if self._is_own(user_id):
            return True
        job = self._job(job_id) if job_id else None
        if job is not None and self.sees_job_id(job_id):
            if phase_id is None:
                return True
            phase = self._phase(phase_id)
            if phase is None or self._sees_phase(phase):
                return True
        if user_id not in self.people:
            return False
        if not self.silo.enabled:
            return True
        if job is not None:
            return self._job_silo_ok(job)
        if phase_id:
            # Work whose phase has since been deleted: no unit to judge by,
            # so it stays Busy (it isn't person-level time).
            return False
        if project_id:
            if project_id not in self._projects:
                from .models import Project

                self._projects[project_id] = (
                    Project.objects.select_related("unit__category", "client")
                    .filter(pk=project_id)
                    .first()
                )
            project = self._projects[project_id]
            if project is None:
                return False
            return self.silo.key_ok(
                self.silo.unit_key(project.unit),
                restricted=self.silo.client_hidden(project.client),
            )
        return True  # person-level time

    def sees_ids(self, user_id, phase_id=None, project_id=None):
        """:meth:`sees` for a stored snapshot (ids, not a slot)."""
        job_id = None
        if phase_id:
            if phase_id not in self._phase_jobs:
                self.load_phases([phase_id])
            job = self._phase_jobs.get(phase_id)
            job_id = job.pk if job is not None else None
        return self.sees_work_ids(
            user_id, job_id=job_id, project_id=project_id, phase_id=phase_id
        )

    def sees_comment(self, comment):
        """A comment shows when the viewer sees the person's schedule and the
        silo rule allows the comment (its writer's unit, D15)."""
        if self._is_own(comment.user_id) or self._is_own(comment.created_by_id):
            return True
        return comment.user_id in self.people and self.silo.comment_ok(comment)

    def sees_comment_ids(self, user_id, unit_id=None, created_by_id=None):
        """:meth:`sees_comment` from ids."""
        from .models import TimeSlotComment

        return self.sees_comment(
            TimeSlotComment(user_id=user_id, unit_id=unit_id, created_by_id=created_by_id)
        )

    @staticmethod
    def hidden_label(slot):
        return BUSY_LABEL if slot.slot_type.is_working else UNAVAILABLE_LABEL


def label_slots_for(viewer, slots):
    """``slots`` as a list, each with ``viewer_label``: the booking's name if
    ``viewer`` may see it (:class:`SlotDetailVisibility`), else Busy /
    Unavailable. Used by clash warnings, so a scheduler can book a borrowed
    person without learning what they're doing for another unit."""
    if hasattr(slots, "select_related"):
        slots = slots.select_related(
            "slot_type",
            "phase__job__unit__category",
            "phase__job__client",
            "project__unit__category",
        )
    vis = SlotDetailVisibility(viewer)
    slots = list(slots)
    vis.prime(slots)
    out = []
    for slot in slots:
        slot.viewer_label = str(slot) if vis.sees(slot) else vis.hidden_label(slot)
        out.append(slot)
    return out


def user_has_unit_perms(user, perms, obj=None, accept_global_perms=False, any_perm=False):
    """The permission test behind the unit/job ``*_or_403`` decorators.

    Passes on a global perm (if ``accept_global_perms``), an object perm on
    ``obj``, or the perm on the governing unit (a Job / Phase's job unit / the
    unit itself). With no ``obj`` it passes if ANY of the user's current
    memberships grants the perms (not just the first) - endpoints like that
    still verify the specific unit/object afterwards. A global grant only
    counts when ``accept_global_perms``. Also used by pages to decide whether
    to offer the edit UI, so the UI and the server agree."""
    if not user.is_authenticated:
        return False
    if isinstance(perms, str):
        perms = [perms]
    check = any if any_perm else all
    if user.is_superuser and user.is_active:
        return True
    if accept_global_perms and all(user.has_perm(perm) for perm in perms):
        return True
    # Only with an object: has_perm(perm, None) is the *global* check, which
    # would let a global grant through despite accept_global_perms=False (P8).
    if obj is not None and check(user.has_perm(perm, obj) for perm in perms):
        return True
    units = []
    if obj:
        if isinstance(obj, Job):
            units = [obj.unit]
        if isinstance(obj, Phase):
            units = [obj.job.unit]
        if isinstance(obj, OrganisationalUnit):
            units = [obj]
    else:
        units = [
            m.unit
            for m in user.unit_memberships.filter(left_date__isnull=True).select_related(
                "unit"
            )
        ]
    return any(
        unit and check(user.has_perm(perm, unit) for perm in perms) for unit in units
    )


def get_unit_40x_or_None(
    request,
    perms,
    obj=None,
    login_url=None,
    redirect_field_name=None,
    return_403=False,
    return_404=False,
    accept_global_perms=False,
    any_perm=False,
):
    login_url = login_url or settings.LOGIN_URL
    redirect_field_name = redirect_field_name or REDIRECT_FIELD_NAME

    # Unauthenticated users are always sent to the login page (regardless of
    # return_403/return_404), so anonymous visitors get a login prompt rather than
    # a bare 403. Only authenticated-but-unauthorised users fall through to the
    # 403/404 handling below.
    if not request.user.is_authenticated:
        from django.contrib.auth.views import redirect_to_login

        return redirect_to_login(
            request.get_full_path(), login_url, redirect_field_name
        )

    has_permissions = user_has_unit_perms(
        request.user,
        perms,
        obj=obj,
        accept_global_perms=accept_global_perms,
        any_perm=any_perm,
    )

    if not has_permissions:
        if return_403:
            if guardian_settings.RENDER_403:
                response = render(request, guardian_settings.TEMPLATE_403)
                response.status_code = 403
                return response
            elif guardian_settings.RAISE_403:
                raise PermissionDenied
            return HttpResponseForbidden()
        if return_404:
            if guardian_settings.RENDER_404:
                response = render(request, guardian_settings.TEMPLATE_404)
                response.status_code = 404
                return response
            elif guardian_settings.RAISE_404:
                raise ObjectDoesNotExist
            return HttpResponseNotFound()
        else:
            from django.contrib.auth.views import redirect_to_login

            return redirect_to_login(
                request.get_full_path(), login_url, redirect_field_name
            )


def _filter_users_on_query(request, cleaned_data=None):
    query = Q()

    # cleaned_data is None when the SchedulerFilter form failed validation.
    # Treat that as "no filters" so a
    # malformed query string degrades to defaults instead of 500ing here — every
    # access below is a .get() with a sensible default.
    if cleaned_data is None:
        cleaned_data = {}

    show_inactive_users = cleaned_data.get("show_inactive_users")

    # Everyone whose schedule the viewer may see: members of units they hold
    # view_users_schedule on (plus themselves), widened below by the teams of any
    # filtered job/phase/project they're allowed to view. EVERY result — including
    # include_user extras — is clamped to this set, so no query-string filter can
    # surface someone the viewer has no right to see.
    allowed_pks = viewable_schedule_user_pks(request.user)

    onboarded_to = cleaned_data.get("onboarded_to")
    if onboarded_to:
        users_onboarded = []
        for client in onboarded_to:
            for onboarded in client.onboarded_users.all():
                if onboarded.is_active:
                    users_onboarded.append(onboarded.user.pk)
        query.add(Q(pk__in=users_onboarded), Q.AND)

    teams = cleaned_data.get("teams")
    if teams:
        users_memberof = []
        for team in teams:
            for usr in team.get_activeMembers():
                users_memberof.append(usr.pk)
        query.add(Q(pk__in=users_memberof), Q.AND)

    # If we're passed a job/phase ID - filter on that.
    # A job/phase you may view the schedule of shows its whole team, even people
    # outside your units (same gate as the job/phase schedule tabs).
    jobs = cleaned_data.get("jobs")
    if jobs:
        for job in jobs:
            team = job.team()
            query.add(Q(pk__in=team), Q.AND)
            if can_view_job_schedule(request.user, job):
                allowed_pks.update(u.pk for u in team)

    phases = cleaned_data.get("phases")
    if phases:
        for phase in phases:
            team = phase.team()
            query.add(Q(pk__in=team), Q.AND)
            if can_view_job_schedule(request.user, phase.job, phase):
                allowed_pks.update(u.pk for u in team)

    # Clients: people booked on any (non-deleted) job for the client. Widens scope
    # only via jobs whose schedule the viewer may see — resolved set-based (global
    # perm / unit perm / jobs they're booked on) rather than a check per job.
    clients = cleaned_data.get("clients")
    if clients:
        client_slots = TimeSlot.objects.filter(
            phase__job__client__in=clients
        ).exclude(phase__job__status=JobStatuses.DELETED)
        viewer = request.user
        if not viewer.has_perm(VIEW_JOB_SCHEDULE_PERM):
            viewable_units = get_objects_for_user(
                viewer, VIEW_JOB_SCHEDULE_PERM, OrganisationalUnit
            )
            own_jobs = TimeSlot.objects.filter(user=viewer).values("phase__job_id")
            client_slots = client_slots.filter(
                Q(phase__job__unit__in=viewable_units) | Q(phase__job_id__in=own_jobs)
            )
        # Never by another silo's work (or a restricted client's they aren't
        # involved with): the filter mustn't reveal who did it.
        from .policy import closed_silo_unit_ids
        from .silo import exclude_hidden_clients

        closed = closed_silo_unit_ids(viewer)
        if closed:
            client_slots = client_slots.exclude(phase__job__unit_id__in=closed)
        client_slots = exclude_hidden_clients(viewer, client_slots, "phase__job__client")
        query.add(Q(pk__in=client_slots.values("user_id")), Q.AND)
        allowed_pks.update(client_slots.values_list("user_id", flat=True))

    # Projects have no team() method - members are users with a timeslot on them.
    # Gated like the project schedule tab (global view_project).
    projects = cleaned_data.get("projects")
    if projects:
        query.add(Q(timeslots__project__in=projects), Q.AND)
        if request.user.has_perm("jobtracker.view_project"):
            allowed_pks.update(
                TimeSlot.objects.filter(project__in=projects).values_list(
                    "user_id", flat=True
                )
            )

    # Now lets apply the filters from the query...
    ## Filter users
    if not show_inactive_users:
        query.add(Q(is_active=True), Q.AND)

    users_q = cleaned_data.get("users")
    if users_q:
        query.add(Q(pk__in=users_q), Q.AND)

    ## Filter org unit
    org_units = cleaned_data.get("org_units")
    org_unit_roles = cleaned_data.get("org_unit_roles")

    if org_units:
        query.add(
            Q(
                unit_memberships__in=OrganisationalUnitMember.objects.filter(
                    unit__in=org_units,
                    roles__in=(
                        org_unit_roles
                        if org_unit_roles
                        else OrganisationalUnitRole.objects.all()
                    ),
                )
            ),
            Q.AND,
        )
    else:
        if org_unit_roles:
            query.add(
                Q(
                    unit_memberships__in=OrganisationalUnitMember.objects.filter(
                        roles__in=org_unit_roles,
                    )
                ),
                Q.AND,
            )

    ## Filter on skills
    skills_specialist = cleaned_data.get("skills_specialist")
    if skills_specialist:
        query.add(
            Q(
                skills__in=UserSkill.objects.filter(
                    skill__in=skills_specialist, rating=UserSkillRatings.SPECIALIST
                )
            ),
            Q.AND,
        )

    skills_can_do_alone = cleaned_data.get("skills_can_do_alone")
    if skills_can_do_alone:
        query.add(
            Q(
                skills__in=UserSkill.objects.filter(
                    skill__in=skills_can_do_alone,
                    rating=UserSkillRatings.CAN_DO_ALONE,
                )
            ),
            Q.AND,
        )

    skills_can_do_support = cleaned_data.get("skills_can_do_support")
    if skills_can_do_support:
        query.add(
            Q(
                skills__in=UserSkill.objects.filter(
                    skill__in=skills_can_do_support,
                    rating=UserSkillRatings.CAN_DO_WITH_SUPPORT,
                )
            ),
            Q.AND,
        )

    # Filter on service
    # This is a bit mind bending. Of the service(s) selected, each will have some desired/needed skills
    # We then need to select the users based off containing a skill in either desired or needed..
    services = cleaned_data.get("services") or []
    for service in services:
        query.add(Q(pk__in=service.can_conduct()), Q.AND)

    # Service categories: people who can deliver ANY service in a chosen
    # category (OR within and across categories). The work itself is
    # highlighted by SchedulerFocus.
    categories = cleaned_data.get("service_categories") or []
    if categories:
        # One prefetch for every service's requirements, then the per-service
        # "can conduct" querysets are OR-ed in as subqueries of the user query
        # (no query per service).
        able = Q(pk__in=[])
        for svc in Service.objects.filter(category__in=categories).prefetch_related(
            "skillsRequired", "skill_requirement_groups__skills"
        ):
            able |= Q(pk__in=svc.can_conduct().values("pk"))
        query.add(able, Q.AND)

    # Filter by job levels
    job_levels = cleaned_data.get("job_levels")
    if job_levels:
        users_with_job_levels = []
        for level in job_levels:
            current_assignments = UserJobLevel.objects.filter(
                job_level=level, is_current=True
            ).values_list("user_id", flat=True)
            users_with_job_levels.extend(current_assignments)
        if users_with_job_levels:
            query.add(Q(pk__in=users_with_job_levels), Q.AND)

    query.add(Q(pk__in=allowed_pks), Q.AND)

    # "Always include" users bypass the other filters, but never the visibility
    # scope above.
    extra_users = cleaned_data.get("include_user")
    if extra_users:
        extra_pks = [u.pk for u in extra_users if u.pk in allowed_pks]
        if extra_pks:
            query.add(Q(pk__in=extra_pks), Q.OR)

    return (
        User.objects.filter(query)
        .distinct()
        .order_by("last_name", "first_name")
        .prefetch_related("timeslots")
    )


def merge_include_users(request, users):
    """Union any ?include_user=<pk> users into a scoped member list, so the
    schedule 'Add User' tool can surface someone not yet scheduled on the
    job/phase. Returns a User QuerySet (get_bulk_stats needs a queryset).

    ``users`` may be None/empty (e.g. a freshly cloned job with no schedule yet).

    Extras are clamped to people the viewer may already see on the scheduler:
    the job/phase gate authorises its own team, not arbitrary user ids (whose
    other commitments would then be returned)."""
    ids = {u.pk for u in users} if users else set()
    allowed = None
    for i in request.GET.getlist("include_user"):
        if str(i).isdigit():
            if allowed is None:
                allowed = viewable_schedule_user_pks(request.user)
            if int(i) in allowed:
                ids.add(int(i))
    return User.objects.filter(pk__in=ids)


def assigned_role_map(job, phase=None):
    """Map user_pk -> [role labels] for a job (optionally a single phase).
    Account Manager / Deputy AM / Scoping come from the job; Lead / Author /
    Tech QA / Pres QA from the phase(s). Used to tag scheduler resources and to
    surface assigned-but-unscheduled people in the team allocation widget."""
    role_map = {}

    def _add(pk, label):
        if not pk:
            return
        lst = role_map.setdefault(pk, [])
        if label not in lst:
            lst.append(label)

    if job is not None:
        _add(job.account_manager_id, "Account Manager")
        _add(job.dep_account_manager_id, "Deputy AM")
        for sid in job.scoped_by.values_list("pk", flat=True):
            _add(sid, "Scoping")
        phases = [phase] if phase is not None else list(job.phases.all())
        for ph in phases:
            _add(ph.project_lead_id, "Lead")
            _add(ph.report_author_id, "Author")
            _add(ph.techqa_by_id, "Tech QA")
            _add(ph.presqa_by_id, "Pres QA")
    return role_map


def job_assigned_role_map(job):
    """Map user_pk -> [job-wide role labels] (Account Manager / Deputy AM /
    Scoping). Unlike ``assigned_role_map`` this excludes the *per-phase* roles
    (Lead / Author / Tech QA / Pres QA), which belong against individual phases."""
    role_map = {}

    def _add(pk, label):
        if not pk:
            return
        lst = role_map.setdefault(pk, [])
        if label not in lst:
            lst.append(label)

    if job is not None:
        _add(job.account_manager_id, "Account Manager")
        _add(job.dep_account_manager_id, "Deputy AM")
        for sid in job.scoped_by.values_list("pk", flat=True):
            _add(sid, "Scoping")
    return role_map


def phase_assigned_role_map(phase):
    """Map user_pk -> [per-phase role labels] for a single phase
    (Lead / Author / Tech QA / Pres QA)."""
    role_map = {}

    def _add(pk, label):
        if not pk:
            return
        lst = role_map.setdefault(pk, [])
        if label not in lst:
            lst.append(label)

    _add(phase.project_lead_id, "Lead")
    _add(phase.report_author_id, "Author")
    _add(phase.techqa_by_id, "Tech QA")
    _add(phase.presqa_by_id, "Pres QA")
    return role_map


def schedule_colours():
    """The configured scheduler colours, read once per request."""
    return {
        key: str(getattr(config, key))
        for key in (
            "SCHEDULE_COLOR_PHASE_CONFIRMED_AWAY",
            "SCHEDULE_COLOR_PHASE_CONFIRMED",
            "SCHEDULE_COLOR_PHASE_AWAY",
            "SCHEDULE_COLOR_PHASE",
            "SCHEDULE_COLOR_PROJECT",
            "SCHEDULE_COLOR_INTERNAL",
            "SCHEDULE_COLOR_COMMENT",
        )
    }


def collect_schedule_slots(
    users, start, end, scope_phases=None, scope_projects=None, hard_scope=True
):
    """Request-independent gather of the raw schedule data for a window.

    Single source of truth for *what is on the schedule* — the TimeSlots,
    Holidays and TimeSlotComments for ``users`` between ``start`` and ``end`` —
    shared by the ``/api/v1/`` schedule endpoints (which feed the vis-timeline
    scheduler) and the scheduler export. Rendering (vis-timeline item shape / colours
    vs. clean REST serialisers) stays with each caller; only data selection and
    scoping live here so the two surfaces cannot drift.

    ``users`` is an iterable/queryset of User. ``start``/``end`` are datetimes.

    Returns a dict:
      - ``timeslots``: prefetched TimeSlot queryset (window- and scope-filtered).
      - ``holidays``: Holiday queryset for the window (caller matches by
        ``user.country``).
      - ``comments``: TimeSlotComment queryset for the window.
      - ``scope_phase_ids`` / ``scope_project_ids``: the scope id sets (or None)
        so callers can fade soft-/out-of-scope slots.
    """
    scope_phase_ids = (
        set(p.pk for p in scope_phases) if scope_phases is not None else None
    )
    scope_project_ids = (
        set(p.pk for p in scope_projects) if scope_projects is not None else None
    )

    slot_qs = TimeSlot.objects.filter(user__in=users, end__gte=start, start__lte=end)
    if scope_project_ids is not None and hard_scope:
        # Hard project scope — restrict to that project's slots only.
        slot_qs = slot_qs.filter(project_id__in=scope_project_ids)
    elif scope_phase_ids is not None and hard_scope:
        # Hard job/phase scope — restrict to that job/phase's slots only.
        slot_qs = slot_qs.filter(phase_id__in=scope_phase_ids)
    slot_qs = slot_qs.prefetch_related(
        "phase",
        "phase__service",
        "phase__job",
        "phase__job__client",
        # (the silo rule reads the owning unit and its category)
        "phase__job__unit__category",
        "project",
        "project__unit__category",
        "slot_type",
        "user",
        "leaverequest",
        "rm_inbound__record",
    )

    holidays = Holiday.objects.filter(date__gte=start.date(), date__lte=end.date())

    comments = TimeSlotComment.objects.filter(
        user__in=users, end__gte=start, start__lte=end
    ).select_related("user", "unit__category")

    return {
        "timeslots": slot_qs,
        "holidays": holidays,
        "comments": comments,
        "scope_phase_ids": scope_phase_ids,
        "scope_project_ids": scope_project_ids,
    }


def collect_schedule_members(users, start, end):
    """Per-user availability/utilisation for a window, request-independent.

    Calls :meth:`UserManager.calculate_bulk_utilization` — the single utilisation
    engine — for the requested window only, and returns plain dicts (availability
    %, utilisation %, business hours) for the ``/api/v1/`` schedule endpoints to
    serialise. ``users`` must be a queryset (the engine calls ``.values_list``).

    Note we deliberately do NOT use ``get_bulk_stats`` here: it also computes the
    "upcoming availability" ranges (~5 extra utilisation passes) that a schedule
    window doesn't need.
    """
    stats = User.objects.calculate_bulk_utilization(users, start, end)
    members = []
    for user_stat in stats["by_user"].values():
        main_org = user_stat["main_org"]
        members.append(
            {
                "user": user_stat["user"].pk,
                "country": str(user_stat["user"].country or "") or None,
                "availability": user_stat.get("available_percentage") or 0,
                "utilisation": user_stat.get("utilisation_percentage") or 0,
                "business_hours": (
                    {
                        "startTime": main_org.businessHours_startTime,
                        "endTime": main_org.businessHours_endTime,
                        "daysOfWeek": main_org.businessHours_days,
                    }
                    if main_org
                    else {"startTime": "", "endTime": "", "daysOfWeek": ""}
                ),
            }
        )
    return members


def scheduler_member_rows(
    request,
    filtered_users=None,
    start=None,
    end=None,
    use_filter_form=True,
    role_job=None,
    role_phase=None,
    include_html=True,
):
    """The scheduler's resource rows (filtered, stat-annotated and ordered).

    Shared by the members feed and the global scheduler XLSX export so both list
    the same people in the same order. ``include_html=False`` skips rendering the
    per-row HTML card, which the export doesn't need.
    """
    data = []
    selected_phases = []
    cleaned_data = None

    if use_filter_form:
        filter_form = SchedulerFilter(request.GET, user=request.user)
        if filter_form.is_valid():
            cleaned_data = filter_form.clean()

            jobs = cleaned_data.get("jobs", [])
            for job in jobs:
                selected_phases.append(job)
            phases = cleaned_data.get("phases", [])
            for phase in phases:
                selected_phases.append(phase)

    if filtered_users is None:
        filtered_users = _filter_users_on_query(request, cleaned_data).prefetch_related(
            "unit_memberships",
            "unit_memberships__unit",
            "job_level_history",
            "job_level_history__job_level",
        )

    # Per-user role map for job/phase-scoped views (Account Manager / Lead /
    # Author / QA etc.), so each resource can be tagged with their role(s).
    role_map = assigned_role_map(role_job, role_phase) if role_job is not None else {}

    # Change FullCalendar format to DateTime
    if not start:
        start = clean_fullcalendar_datetime(request.GET.get("start", None))
    if not end:
        end = clean_fullcalendar_datetime(request.GET.get("end", None))

    stats = User.objects.get_bulk_stats(
        filtered_users,
        start_date=start,
        end_date=end,
    )

    # Check if we need to order by distance
    filter_by_city = cleaned_data.get("filter_by_city") if cleaned_data else None
    ordering = cleaned_data.get("ordering", "title") if cleaned_data else "title"
    ordering_direction = (
        cleaned_data.get("ordering_direction", False) if cleaned_data else False
    )

    if filter_by_city and ordering == "distance":
        # Sort users by distance to the selected city
        user_distance_pairs = []
        for user_id, user_stat in stats["current"]["by_user"].items():
            user = user_stat["user"]
            distance = user.get_distance_to_city(filter_by_city)
            user_distance_pairs.append((user_stat, distance))

        # Sort by distance (closest first by default, or farthest first if reverse)
        reverse_sort = ordering_direction
        user_distance_pairs.sort(
            key=lambda x: (x[1] is None, x[1] or float("inf")), reverse=reverse_sort
        )
    else:
        # Convert to list for consistent processing
        user_distance_pairs = [
            (user_stat, None) for user_stat in stats["current"]["by_user"].values()
        ]

        # Apply other ordering if not distance-based
        if ordering == "title":
            user_distance_pairs.sort(
                key=lambda x: x[0]["user_name"], reverse=ordering_direction
            )
        elif ordering == "last_name, first_name":
            user_distance_pairs.sort(
                key=lambda x: (x[0]["user"].last_name, x[0]["user"].first_name),
                reverse=ordering_direction,
            )
        elif ordering == "availability":
            user_distance_pairs.sort(
                key=lambda x: x[0]["available_percentage"] or 0,
                reverse=ordering_direction,
            )
        elif ordering == "util":
            user_distance_pairs.sort(
                key=lambda x: x[0]["utilisation_percentage"] or 0,
                reverse=ordering_direction,
            )
        elif ordering == "seniority":
            # This would need to be implemented based on job levels
            pass

    # Single query for all current job levels — avoids one query per user in the loop
    _stat_user_ids = [s["user_id"] for s in stats["current"]["by_user"].values()]
    _job_level_map = {
        ujl.user_id: ujl
        for ujl in UserJobLevel.objects.filter(
            user_id__in=_stat_user_ids, is_current=True
        ).select_related("job_level")
    }

    for user_stat, distance in user_distance_pairs:
        user = user_stat["user"]
        user_title = user_stat["user_name"]
        main_org = user_stat["main_org"]
        user_roles = role_map.get(user.pk, [])

        current_job_level = _job_level_map.get(user.pk)
        # Stamp the fast-path attribute so get_table_display_html's template
        # call to u.get_current_level() uses the already-fetched value.
        user._current_levels = [current_job_level] if current_job_level else []
        job_level_order = (
            current_job_level.job_level.order if current_job_level else 999
        )
        job_level_label = (
            str(current_job_level.job_level) if current_job_level else "No Level"
        )

        data.append(
            {
                "id": user.pk,
                "title": user_title,
                "roles": user_roles,
                "first_name": user.first_name,
                "last_name": user.last_name,
                "availability": (
                    user_stat["available_percentage"]
                    if user_stat["available_percentage"]
                    else 0
                ),
                "util": (
                    user_stat["utilisation_percentage"]
                    if user_stat["utilisation_percentage"]
                    else 0
                ),
                "seniority": job_level_order,
                "job_level": job_level_label,
                "org_unit": main_org.name if main_org else "",
                "url": user.get_absolute_url(),
                "html_view": (
                    user.get_table_display_html(
                        cleaned_data.get("compressed_view", False)
                        if cleaned_data
                        else False
                    )
                    if include_html
                    else ""
                ),
                "distance": round(distance, 1) if distance is not None else None,
                "distance_display": (
                    f"{round(distance, 1)} km" if distance is not None else "N/A"
                ),
                "businessHours": (
                    {
                        "startTime": main_org.businessHours_startTime,
                        "endTime": main_org.businessHours_endTime,
                        "daysOfWeek": main_org.businessHours_days,
                    }
                    if main_org
                    else {
                        "startTime": "",
                        "endTime": "",
                        "daysOfWeek": "",
                    }
                ),
                "workingHours": (
                    {
                        "startTime": main_org.businessHours_startTime,
                        "endTime": main_org.businessHours_endTime,
                        "daysOfWeek": main_org.businessHours_days,
                    }
                    if main_org
                    else {
                        "startTime": "",
                        "endTime": "",
                        "daysOfWeek": "",
                    }
                ),
            }
        )

    return data


def available_day_runs(
    start_date, end_date, business_days, holiday_dates, occupied_dates
):
    """Contiguous runs of AVAILABLE days in ``[start_date, end_date]`` (inclusive).

    A day is available if it is one of the user's working weekdays, is not a
    public holiday, and has NO booking at all (``occupied_dates`` — any timeslot,
    whether delivery/internal work or leave/sick). Runs break on any non-available
    day — including weekends — so weekends, holidays and booked days are never
    shaded. Returns ``[(run_start_date, run_end_date), ...]``.
    """
    from datetime import timedelta

    runs = []
    run_start = run_end = None
    cur = start_date
    while cur <= end_date:
        # Their business-days scheme is Sunday==0, Monday==1 … which matches
        # ``weekday() + 1`` for Mon–Fri (see working_day_runs).
        available = (
            (cur.weekday() + 1) in business_days
            and cur not in holiday_dates
            and cur not in occupied_dates
        )
        if available:
            if run_start is None:
                run_start = cur
            run_end = cur
        elif run_start is not None:
            runs.append((run_start, run_end))
            run_start = run_end = None
        cur += timedelta(days=1)
    if run_start is not None:
        runs.append((run_start, run_end))
    return runs


class SchedulerFocus:
    """The work a SchedulerFilter "highlights": its jobs, phases, clients, projects
    and service categories.

    When any are selected, every slot that doesn't match — other clients' work,
    unselected projects, internal time, leave — is *unfocused*: faded on screen
    (never hidden by default, so nobody is overbooked because their other work
    was filtered out of view) and greyed in the export. The toolbar's "Other
    slots" toggle can hide unfocused slots for a clean view.
    """

    def __init__(self, cleaned_data=None):
        cleaned_data = cleaned_data or {}

        def pks(name):
            return {obj.pk for obj in cleaned_data.get(name) or []}

        self.job_ids = pks("jobs")
        self.phase_ids = pks("phases")
        self.client_ids = pks("clients")
        self.project_ids = pks("projects")
        self.category_ids = pks("service_categories")

    @property
    def active(self):
        return bool(
            self.job_ids or self.phase_ids or self.client_ids or self.project_ids
            or self.category_ids
        )

    def is_unfocused(self, slot):
        if not self.active:
            return False
        if slot.is_delivery():
            phase = slot.phase_or_none
            return phase is None or not (
                phase.pk in self.phase_ids
                or phase.job_id in self.job_ids
                or phase.job.client_id in self.client_ids
                or (
                    self.category_ids
                    and phase.service_id
                    and phase.service.category_id in self.category_ids
                )
            )
        if slot.is_project():
            return slot.project_id not in self.project_ids
        return True  # internal time, leave, etc.


