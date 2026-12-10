"""The silo policy: the only place the rules of docs/planning/unit_silos.md
live (Phase 4). Nothing here decides who may open a job - that's
:mod:`jobtracker.job_visibility`. This decides what a booking *shows*.

Keys
    Every unit has a **silo key**: ``OPEN`` unless it's (effectively) siloed,
    then its category's key (or a key of its own when it has no category).
    A viewer holds the keys of their current units; a viewer in no unit holds
    ``OPEN``.

Detail rule (for work: phase and project bookings)
    The viewer sees what a booking is when any of these hold:

    - it's their own booking;
    - they're a superuser;
    - they may open the booking's job (the job gate);
    - the booking's key is one of theirs, or they may see all silos
      (``jobtracker.view_all_silos``) - and the job's client isn't restricted.

    Otherwise it's **Busy**. Person-level time (internal, leave,
    unavailability) has no key: it isn't redacted by silo (D4).

Comments
    A comment's key is the key of the unit it was written under (D15); an
    older comment without one takes the person's siloed key if they have one,
    else ``OPEN``. Hidden comments are left out, not shown as Busy.

With the ``UNIT_SILOS_ENABLED`` setting off every check here passes, so
behaviour is exactly as before.
"""

from constance import config

OPEN = "open"
VIEW_ALL_SILOS = "jobtracker.view_all_silos"
_INVOLVED_CACHE = "_silo_involved_client_ids"


def silos_enabled():
    return bool(getattr(config, "UNIT_SILOS_ENABLED", False))


def unit_silo_key(unit):
    """``OPEN`` or the silo ``unit`` belongs to."""
    if unit is None or not unit.effective_is_siloed:
        return OPEN
    if unit.category_id:
        return "category:{}".format(unit.category_id)
    return "unit:{}".format(unit.pk)


def user_silo_keys(user):
    """The silo keys ``user`` holds (their current units'; ``OPEN`` if none)."""
    from .models import OrganisationalUnit

    units = OrganisationalUnit.objects.filter(
        members__member=user, members__left_date__isnull=True
    ).select_related("category")
    keys = {unit_silo_key(u) for u in units}
    return keys or {OPEN}


def can_see_all_silos(user):
    if not user or not user.is_authenticated:
        return False
    if user.is_superuser and user.is_active:
        return True
    return user.has_perm(VIEW_ALL_SILOS)


def sharing_units(unit_pks):
    """Category schedule sharing (Phase 6): the units whose schedules the
    holders of ``view_users_schedule`` on ``unit_pks`` also see. A unit that
    shares (its own setting, else its category's) opens up every other
    sharing unit of its category. Empty with unit silos off."""
    from .models import OrganisationalUnit

    if not silos_enabled() or not unit_pks:
        return set()
    def sharing(units):
        return {
            u.pk: u.category_id
            for u in units
            if u.category_id and u.effective_share_schedules
        }

    mine = sharing(
        OrganisationalUnit.objects.filter(pk__in=unit_pks).select_related("category")
    )
    if not mine:
        return set()
    peers = sharing(
        OrganisationalUnit.objects.filter(
            category_id__in=set(mine.values())
        ).select_related("category")
    )
    return set(peers) - set(unit_pks)


class SiloViewer:
    """One viewer's silo checks, memoised (build one per request)."""

    def __init__(self, viewer, enabled=None):
        self.viewer = viewer
        self.enabled = silos_enabled() if enabled is None else enabled
        self._keys = None
        self._cross = None
        self._unit_keys = {}
        self._person_keys = {}
        self._involved = None

    # -- what the viewer holds ---------------------------------------------

    @property
    def keys(self):
        if self._keys is None:
            self._keys = user_silo_keys(self.viewer)
        return self._keys

    @property
    def cross_silo(self):
        if self._cross is None:
            self._cross = can_see_all_silos(self.viewer)
        return self._cross

    @property
    def is_superuser(self):
        return bool(self.viewer.is_superuser and self.viewer.is_active)

    # -- keys of things ----------------------------------------------------

    def unit_key(self, unit):
        if unit is None:
            return OPEN
        if unit.pk not in self._unit_keys:
            self._unit_keys[unit.pk] = unit_silo_key(unit)
        return self._unit_keys[unit.pk]

    def person_key(self, user_id):
        """A person's own siloed key (for legacy comments), else ``OPEN``."""
        if user_id not in self._person_keys:
            from .models import OrganisationalUnit

            key = OPEN
            for unit in (
                OrganisationalUnit.objects.filter(
                    members__member_id=user_id, members__left_date__isnull=True
                )
                .select_related("category")
                .order_by("pk")  # the same key every time for someone in two silos
            ):
                k = unit_silo_key(unit)
                if k != OPEN:
                    key = k
                    break
            self._person_keys[user_id] = key
        return self._person_keys[user_id]

    @staticmethod
    def work_unit(slot):
        """The unit that owns a work booking, or ``None`` (person-level)."""
        if slot.phase_id:
            return slot.phase.job.unit
        if slot.project_id:
            return slot.project.unit
        return None

    @staticmethod
    def work_client(slot):
        if slot.phase_id:
            return slot.phase.job.client
        if slot.project_id:
            return slot.project.client
        return None

    # -- decisions ---------------------------------------------------------

    def key_ok(self, key, restricted=False):
        """The silo part of the detail rule, for a booking with ``key``.
        (The job gate and own-booking clauses are the caller's: see
        ``SlotDetailVisibility``.)"""
        if not self.enabled:
            return True
        if self.is_superuser:
            return True
        if restricted:
            return False  # needs the job gate (D12)
        if self.cross_silo:
            return True
        return key in self.keys

    def work_ok(self, slot):
        """Whether the silo rule lets the viewer see ``slot``'s details,
        before the job gate. Person-level slots always pass."""
        if not self.enabled:
            return True
        if slot.user_id == self.viewer.pk:
            return True
        unit = self.work_unit(slot)
        if unit is None and not slot.phase_id and not slot.project_id:
            return True
        client = self.work_client(slot)
        if slot.phase_id:
            # A restricted client's job work needs the job gate (the caller's).
            restricted = bool(client is not None and client.is_restricted)
        else:
            # Projects have no job gate: involvement with the client clears it.
            restricted = self.client_hidden(client)
        return self.key_ok(self.unit_key(unit), restricted=restricted)

    def client_hidden(self, client):
        """Whether ``client`` is a restricted client the viewer isn't
        involved with (D12)."""
        if client is None or not client.is_restricted:
            return False
        if self._involved is None:
            self._involved = involved_client_ids(self.viewer)
        return client.pk not in self._involved

    def unit_key_by_id(self, unit_id):
        """:meth:`unit_key` from a pk, memoised (no query when known)."""
        if unit_id not in self._unit_keys:
            from .models import OrganisationalUnit

            self._unit_keys[unit_id] = unit_silo_key(
                OrganisationalUnit.objects.select_related("category")
                .filter(pk=unit_id)
                .first()
            )
        return self._unit_keys[unit_id]

    def comment_key(self, comment):
        if comment.unit_id:
            # By id first: a comment built from ids (a live update) has no
            # unit loaded, and the key is memoised per unit anyway.
            if comment.unit_id not in self._unit_keys and "unit" in comment._state.fields_cache:
                return self.unit_key(comment.unit)
            return self.unit_key_by_id(comment.unit_id)
        return self.person_key(comment.user_id)

    def comment_ok(self, comment):
        if not self.enabled:
            return True
        if comment.user_id == self.viewer.pk or comment.created_by_id == self.viewer.pk:
            return True
        return self.key_ok(self.comment_key(comment))


def comment_q(viewer):
    """:meth:`SiloViewer.comment_ok` as a filter for a comment queryset, or
    ``None`` when nothing is filtered (silos off, superusers, holders of
    ``view_all_silos``)."""
    from django.db.models import Q

    from .models import OrganisationalUnit, OrganisationalUnitMember

    silo = SiloViewer(viewer)
    if not silo.enabled or silo.is_superuser or silo.cross_silo:
        return None
    keys = silo.keys
    units = list(OrganisationalUnit.objects.select_related("category"))
    held = [u.pk for u in units if unit_silo_key(u) in keys]
    siloed = {u.pk: unit_silo_key(u) for u in units if unit_silo_key(u) != OPEN}
    # A unit-less (older) comment takes its person's first siloed key (as
    # person_key), else OPEN.
    person_keys = {}
    for member_id, unit_id in (
        OrganisationalUnitMember.objects.filter(unit_id__in=siloed, left_date__isnull=True)
        .order_by("unit_id")
        .values_list("member_id", "unit_id")
    ):
        person_keys.setdefault(member_id, siloed[unit_id])
    if OPEN in keys:
        legacy = Q(unit__isnull=True) & ~Q(
            user_id__in=[p for p, k in person_keys.items() if k not in keys]
        )
    else:
        legacy = Q(unit__isnull=True, user_id__in=[p for p, k in person_keys.items() if k in keys])
    return (
        Q(user_id=viewer.pk)
        | Q(created_by_id=viewer.pk)
        | Q(unit_id__in=held)
        | legacy
    )


# -- restricted clients (D7, D12) -------------------------------------------


def restricted_clients_apply(user):
    """Whether restricted clients are hidden from ``user`` (silos on, and not
    a superuser)."""
    if not silos_enabled():
        return False
    return not (user and user.is_authenticated and user.is_superuser and user.is_active)


def involved_client_ids(user):
    """Clients ``user`` is involved with (D12): account / tech account
    manager on the client, a direct permission on it, or on the team of one
    of its jobs (including the job's (deputy) account manager). Not unit
    membership, not ``view_all_silos``."""
    from django.db.models import Q
    from guardian.shortcuts import get_objects_for_user

    from .job_visibility import job_team_q
    from .models import Client, Job

    if not user or not user.is_authenticated:
        return frozenset()
    # Asked many times a request (every list, queue and gate): computed once
    # per user object, i.e. per request (a long-lived socket re-reads its user).
    cached = user.__dict__.get(_INVOLVED_CACHE)
    if cached is not None:
        return cached
    ids = set(
        Client.objects.filter(
            Q(account_managers=user) | Q(tech_account_managers=user)
        ).values_list("pk", flat=True)
    )
    ids |= set(
        get_objects_for_user(
            user, "jobtracker.view_client", klass=Client, accept_global_perms=False
        ).values_list("pk", flat=True)
    )
    ids |= set(
        Job.objects.filter(job_team_q(user), client__isnull=False).values_list(
            "client_id", flat=True
        )
    )
    ids = frozenset(ids)
    user.__dict__[_INVOLVED_CACHE] = ids
    return ids


def forget_involvement(user):
    """Drop ``user``'s cached :func:`involved_client_ids` (after a change to
    what they're involved with, within the same request)."""
    user.__dict__.pop(_INVOLVED_CACHE, None)


def visible_clients(user, queryset):
    """``queryset`` of clients without the restricted ones ``user`` isn't
    involved with."""
    from django.db.models import Q

    if not restricted_clients_apply(user):
        return queryset
    return queryset.filter(Q(is_restricted=False) | Q(pk__in=involved_client_ids(user)))


def can_see_client(user, client):
    if client is None or not client.is_restricted:
        return True
    if not restricted_clients_apply(user):
        return True
    return client.pk in involved_client_ids(user)


def exclude_hidden_clients(user, queryset, client_path):
    """``queryset`` without rows whose client (at ``client_path``, e.g.
    ``"job__client"``) is a restricted client hidden from ``user``. For the
    unit-wide lists (dashboard queues, alarms, the unit board) that select
    by unit role rather than through the job rule."""
    from django.db.models import Q

    if not restricted_clients_apply(user):
        return queryset
    return queryset.filter(
        Q(**{client_path + "__isnull": True})
        | Q(**{client_path + "__is_restricted": False})
        | Q(**{client_path + "__in": involved_client_ids(user)})
    )
