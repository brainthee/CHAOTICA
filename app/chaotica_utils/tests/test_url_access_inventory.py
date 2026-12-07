"""URL access inventory: every route is requested as an anonymous visitor and
as a signed-in user with NO roles, units or permissions.

Phase 0 of the unit-silos work (docs/planning/unit_silos.md). Nothing here
changes behaviour; it pins down which pages hand content to someone who has
no business seeing it, so a new ungated view (or a regression) fails loudly.

- Anonymous: every route must redirect to sign-in, or refuse (401/403/404/405),
  unless it's in ``PUBLIC_ROUTES``.
- Zero-permission user: every route must refuse or redirect, unless it's in
  ``OPEN_TO_ANY_USER`` (pages any signed-in person may open) — that list is
  the inventory, reviewed by hand. Entries tagged with a plan ID (L*/P*) are
  known leaks to close; removing the fix's entry is part of the fix.

Routes are filled with ids/slugs that match nothing, so a "200" means the view
produced a page without finding (or checking) an object.

Set ``URL_INVENTORY_REPORT=/path.json`` to dump every route's status for review.
"""

import json
import os
import re
import uuid

from django.test import TestCase, Client
from django.urls import URLPattern, URLResolver, get_resolver

from chaotica_utils.models import User

# Third-party / framework mounts that have their own gates (Django admin,
# admindocs, SQL explorer and debug toolbar are staff-only; static/media are
# files). Checked separately below where it matters.
SKIP_PREFIXES = (
    "admin/",
    "__debug__/",
    "static/",
    "media/",
    "select2/",  # django-select2's own field cache endpoint
    "explorer/",  # django-sql-explorer: non-staff get the admin login form
    "oauth2/",  # ADFS: fetches the IdP's OpenID config over the network
)

DUMMY = {
    "int": "987654321",
    "str": str(uuid.UUID(int=0)),
    "slug": str(uuid.UUID(int=0)),
    "uuid": str(uuid.UUID(int=0)),
    "path": "zz-no-such-thing",
}

_CONVERTER = re.compile(r"<(?:(?P<conv>[a-z]+):)?(?P<name>\w+)>")


def _routes(patterns=None, prefix=""):
    """Every concrete route as a path string (converters filled with dummies).

    Regex routes are kept only when they contain no capture groups."""
    if patterns is None:
        patterns = get_resolver().url_patterns
    for p in patterns:
        raw = str(p.pattern)
        if raw.startswith("^") or raw.endswith("$") or "(?" in raw:
            if "(" in raw:
                continue  # regex with groups: can't fill reliably
            raw = raw.lstrip("^").rstrip("$")
        part = _CONVERTER.sub(lambda m: DUMMY.get(m.group("conv") or "str", DUMMY["str"]), raw)
        if isinstance(p, URLResolver):
            yield from _routes(p.url_patterns, prefix + part)
        elif isinstance(p, URLPattern):
            yield prefix + part, p.name or ""


def all_routes():
    seen = {}
    for path, name in _routes():
        if any(path.startswith(s) for s in SKIP_PREFIXES):
            continue
        seen.setdefault("/" + path, name)
    return seen


# Pages an anonymous visitor may open (sign-in, sign-up, password reset, the
# public calendar feeds which are keyed by a secret UUID, OAuth endpoints).
# Keyed by route NAME so the list survives path changes.
PUBLIC_ROUTES = {
    "login",  # /auth/login/ and /api-auth/login/
    "password_reset",
    "password_reset_done",
    "password_reset_confirm",
    "password_reset_complete",
    "signup",
    "get_quote",  # random footer quote
    "meta",  # /api/v1/meta/: product name, version, feature flags
    # Honeypots (log and return a fake page)
    "honeypot_shell",
    "/c99.php",
    "/cmd.php",
    "/wso.php",
    "/uploads/shell.php",
    "/wp-content/uploads/shell.php",
}

# Pages any signed-in user with no roles / units / perms may open. Reviewed
# inventory; see module docstring.
OPEN_TO_ANY_USER = {
    # Own account / session / preferences / notifications
    "dashboard",
    "password_change",
    "password_change_done",
    "session_status",
    "notification_settings",
    "get_notification_types",
    "get_user_subscriptions",
    "me",
    "me-alarms",
    "me-dashboard",
    "me-preferences",
    "me-schedule",
    "notifications",
    "notifications-unread-count",
    # API root / schema / docs
    "api-root",
    "schema",
    "redoc",
    "swagger-ui",
    # Scoped API lists (rows filtered by policy; checked by ROWS_ALLOWED below)
    "awarding-body-list",
    "client-list",
    "contact-list",
    "framework-list",
    "job-list",
    "leave-request-list",
    "note-list",
    "org-unit-list",
    "organisationalunit-list",
    "phase-list",
    "project-list",
    "qualification-list",
    "qualification-record-list",
    "schedule-actions",
    "schedule-bounds",
    "schedule-list",
    "schedule-resources",
    "scoping-template-list",
    "search",
    "service-category-list",
    "service-list",
    "skill-category-list",
    "skill-list",
    "skill-matrix",
    "timeslot-comment-list",
    "timeslot-list",
    "timeslot-type-list",
    "user-list",
    "user-skill-list",
    # Own profile pages (leave, qualifications, skills, tokens, calendar feeds)
    "view_own_leave",
    "request_own_leave",
    "request_own_leave_preview",
    "view_own_qualifications",
    "add_own_qualification",
    "view_team_qualifications",  # scoped to own reports
    "view_own_skill_suggestions",
    "reset_own_api_token",
    "revoke_own_api_token",
    "reset_cal_feed",  # NOTE: state-changing GET (own feed key)
    "reset_cal_family_feed",  # NOTE: state-changing GET (own feed key)
    "view_own_schedule_timeslots",
    "view_own_schedule_holidays",
    # Shells whose data loads from scoped APIs / scoped querysets
    "view_scheduler",
    "manage_leave",
    "review_history",
    "index",  # reporting home
    "report_list",
    "wizard_select_data_area",
    "view_stats",  # empty template
    "view_reports",  # empty template
    "job_level_list",  # level names and head counts (reference data)
    # Autocompletes
    "user-autocomplete",
    "org-unit-autocomplete",
    "org-unit-role-autocomplete",
    # KNOWN LEAK L9: returns every unit's project titles.
    "project-autocomplete",
}

# Of those, the ones allowed to return rows to a user with no permissions:
# their own data, reference data, and people / unit names (D8 - units and
# their membership are visible to all).
ROWS_ALLOWED = {
    "notifications",  # own
    "user-list",  # self
    "user-autocomplete",
    "org-unit-autocomplete",
    "org-unit-role-autocomplete",
    "timeslot-type-list",
    # KNOWN LEAK L9: project titles from every unit.
    "project-autocomplete",
}

# Routes that currently 500 for an unknown id (should 404) - tracked, not
# allowed to grow.
KNOWN_ERRORS = {
}


_EMPTY_JSON = (b'{"results": [], "pagination": {"more": false}}',
               b'{"results": [], "more": false, "pagination": {"more": false}}')


def _row_count(resp):
    """Rows in a JSON list response (DRF page / select2 results), else None."""
    if "json" not in resp.get("Content-Type", ""):
        return None
    try:
        data = json.loads(resp.content)
    except ValueError:
        return None
    if isinstance(data, list):
        return len(data)
    if isinstance(data, dict):
        for key in ("results", "items", "data"):
            if isinstance(data.get(key), list):
                return len(data[key])
    return None


def _gives_nothing(resp):
    """A 200 that carries no data: an empty autocomplete or a sign-in form."""
    body = resp.content.strip()
    if body in _EMPTY_JSON:
        return True
    return b'name="password"' in body and b"<form" in body


# Views that opt out of SignInRequiredMiddleware with @login_not_required,
# by route name (or path when unnamed). Adding one is a security decision:
# a signed-out caller is untrusted.
SIGNED_OUT_VIEWS = {
    "login",  # also /api-auth/login/
    "logout",
    "password_reset",
    "password_reset_done",
    "password_reset_confirm",
    "password_reset_complete",
    "signup",
    "session_status",  # 401s a signed-out caller
    "maintenance",
    "health_check",  # own API key
    "get_quote",  # sign-in card
    "view_own_schedule_feed",  # secret key in the URL
    "view_own_schedule_feed_family",  # secret key in the URL
    "adfs-login-resilient",
    # OAuth2 provider: authorize sends a signed-out user to sign in itself;
    # token / revoke authenticate the client.
    "authorize",
    "token",
    "revoke-token",
    "honeypot_shell",
    "/c99.php",
    "/cmd.php",
    "/wso.php",
    "/uploads/shell.php",
    "/wp-content/uploads/shell.php",
}


# API views (DRF) sign the caller in themselves, so they all opt out of the
# middleware; these are the ones whose permissions let a signed-out caller in.
SIGNED_OUT_API_VIEWS = {
    "meta",  # product name / version / feature flags, read before sign-in
}


def _drf_view(callback):
    from rest_framework.views import APIView

    cls = getattr(callback, "cls", None)
    return cls if isinstance(cls, type) and issubclass(cls, APIView) else None


def _opted_out_views():
    """(non-API views opting out of sign-in, API views open to signed-out callers)"""
    from rest_framework.permissions import AllowAny

    views, api = set(), set()
    for path, name, callback in _routes_with_callbacks():
        if any(path.startswith(s) for s in SKIP_PREFIXES):
            continue
        key = name or "/" + path
        cls = _drf_view(callback)
        if cls is not None:
            perms = list(getattr(callback, "initkwargs", {}).get("permission_classes") or cls.permission_classes)
            if not perms or any(p is AllowAny for p in perms):
                api.add(key)
        elif not getattr(callback, "login_required", True):
            views.add(key)
    return views, api


def _routes_with_callbacks(patterns=None, prefix=""):
    if patterns is None:
        patterns = get_resolver().url_patterns
    for p in patterns:
        raw = str(p.pattern).lstrip("^").rstrip("$")
        if isinstance(p, URLResolver):
            yield from _routes_with_callbacks(p.url_patterns, prefix + raw)
        elif isinstance(p, URLPattern):
            yield prefix + raw, p.name or "", p.callback


class SignInByDefaultTests(TestCase):
    maxDiff = None

    def test_only_listed_views_opt_out_of_sign_in(self):
        views, api = _opted_out_views()
        self.assertEqual(sorted(views - SIGNED_OUT_VIEWS), [],
                         "views opting out of sign-in that aren't on SIGNED_OUT_VIEWS")
        self.assertEqual(sorted(api - SIGNED_OUT_API_VIEWS), [],
                         "API views open to signed-out callers that aren't on SIGNED_OUT_API_VIEWS")

    def test_an_undecorated_view_is_closed_to_signed_out_callers(self):
        # health_check aside, nothing under /ops/ opts out: spot-check one that
        # forgot its own @login_required would still be closed.
        from django.contrib.auth.middleware import LoginRequiredMiddleware
        from django.test import RequestFactory
        from django.contrib.auth.models import AnonymousUser

        from chaotica_utils.middleware.signin import SignInRequiredMiddleware

        self.assertTrue(issubclass(SignInRequiredMiddleware, LoginRequiredMiddleware))
        req = RequestFactory().get("/anything/")
        req.user = AnonymousUser()
        req.resolver_match = None
        resp = SignInRequiredMiddleware(lambda r: None).process_view(req, lambda r: None, (), {})
        self.assertEqual(resp.status_code, 302)

    def test_api_answers_signed_out_callers_itself(self):
        resp = Client(HTTP_HOST="localhost").get("/api/v1/jobs/")
        self.assertIn(resp.status_code, (401, 403))


class UrlAccessInventoryTests(TestCase):
    maxDiff = None

    @classmethod
    def setUpTestData(cls):
        from datetime import timedelta

        from django.utils import timezone

        from jobtracker.enums import DefaultTimeSlotTypes, PhaseStatuses, TimeSlotDeliveryRole
        from jobtracker.models import (
            Client as ClientModel, Job, OrganisationalUnit, OrganisationalUnitMember,
            Phase, Project, TimeSlot, TimeSlotComment, TimeSlotType,
        )

        # The first user is auto-promoted to superuser; burn that on a
        # throwaway so the probe user really has nothing.
        owner = User.objects.create_user(email="first@test.com", password="pw12345")
        cls.nobody = User.objects.create_user(email="nobody@test.com", password="pw12345")
        assert not cls.nobody.is_superuser
        cls.nobody.groups.clear()
        cls.nobody.user_permissions.clear()

        # Another unit's work, so a list that leaks returns rows.
        worker = User.objects.create_user(email="worker@test.com", password="pw12345")
        unit = OrganisationalUnit.objects.create(name="Other Unit")
        OrganisationalUnitMember.objects.create(unit=unit, member=worker)
        client = ClientModel.objects.create(name="Other Client")
        job = Job.objects.create(unit=unit, client=client, title="Other Job",
                                 created_by=owner, account_manager=owner)
        phase = Phase.objects.create(job=job, title="Other Phase",
                                     status=PhaseStatuses.SCHEDULED_CONFIRMED)
        start = timezone.now().replace(microsecond=0)
        TimeSlot.objects.create(
            user=worker, phase=phase, deliveryRole=TimeSlotDeliveryRole.DELIVERY,
            slot_type=TimeSlotType.get_builtin_object(DefaultTimeSlotTypes.DELIVERY),
            start=start, end=start + timedelta(hours=8),
        )
        TimeSlotComment.objects.create(user=worker, start=start, end=start + timedelta(hours=8),
                                       comment="Secret note")
        Project.objects.create(unit=unit, title="Other Project", created_by=owner)

    def _probe(self, client):
        results = {}
        for path, name in sorted(all_routes().items()):
            try:
                resp = client.get(path, follow=False)
                status = resp.status_code
                if status == 200 and _gives_nothing(resp):
                    status = "200-empty"
                rows = _row_count(resp) if status == 200 else None
            except Exception as exc:  # noqa: BLE001 - recorded, not hidden
                status = "EXC:" + type(exc).__name__
                rows = None
            results[path] = {"name": name, "status": status, "rows": rows}
        return results

    def _report(self, label, results):
        out = os.environ.get("URL_INVENTORY_REPORT")
        if not out:
            return
        data = {}
        if os.path.exists(out):
            with open(out) as fh:
                data = json.load(fh)
        data[label] = results
        with open(out, "w") as fh:
            json.dump(data, fh, indent=1, sort_keys=True)

    def _check(self, label, results, allowed_names):
        leaks, errors = [], []
        for path, r in results.items():
            st = r["status"]
            key = r["name"] or path
            if st == "200-empty":
                continue
            if isinstance(st, str) or st >= 500:
                if key not in KNOWN_ERRORS:
                    errors.append("{} {} [{}]".format(st, path, key))
            elif st == 200 and key not in allowed_names:
                leaks.append("{} [{}]".format(path, key))
            elif st == 200 and r.get("rows") and key not in ROWS_ALLOWED:
                leaks.append("{} [{}] returned {} row(s)".format(path, key, r["rows"]))
        self.assertEqual(errors, [], "{}: routes erroring on unknown ids".format(label))
        self.assertEqual(leaks, [], "{}: routes answering 200 that aren't on the allowlist".format(label))

    def test_anonymous_is_refused_everywhere_but_public_pages(self):
        results = self._probe(Client(HTTP_HOST="localhost"))
        self._report("anonymous", results)
        self._check("anonymous", results, PUBLIC_ROUTES)

    def test_user_without_permissions_only_reaches_open_pages(self):
        c = Client(HTTP_HOST="localhost")
        c.force_login(self.nobody)
        results = self._probe(c)
        self._report("nobody", results)
        self._check("nobody", results, PUBLIC_ROUTES | OPEN_TO_ANY_USER)


class SignedOutAdfsTests(TestCase):
    def test_adfs_callback_isnt_sent_back_to_sign_in(self):
        # The identity provider's response must reach ADFS's own view.
        from django.urls import reverse

        resp = Client(HTTP_HOST="localhost").get(reverse("django_auth_adfs:callback"))
        self.assertNotIn("/auth/login/?next=", resp.get("Location", ""))
