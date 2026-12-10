from django.urls import reverse
from menu import Menu, MenuItem
from chaotica_utils.utils import PermMenuItem, GroupMenuItem
from .views.lcr import can_view_any_lcr


def _auth(request):
    return request.user.is_authenticated


def _per_request(name, compute):
    # Menus are built on every page and these checks query: once a request.
    def check(request):
        cached = request.__dict__.get(name)
        if cached is None:
            cached = request.__dict__[name] = bool(compute(request))
        return cached

    return check


def _job_list_check(request):
    # Any site role, or a role in a unit.
    from .job_visibility import can_use_job_list

    return can_use_job_list(request.user)


def _units_check(request):
    # A lead or member with no site role still reaches their own unit.
    from .views.orgunit import can_view_any_unit

    return request.user.is_authenticated and can_view_any_unit(request.user)


_can_use_job_list = _per_request("_menu_job_list", _job_list_check)
_can_view_units = _per_request("_menu_units", _units_check)


Menu.add_item(
    "add",
    MenuItem(
        "Add Job",
        reverse("job_create"),
        check=_can_use_job_list,
        icon="cubes",
        weight=1,
    ),
)


Menu.add_item(
    "user",
    MenuItem(
        "My Qualifications",
        reverse("view_own_qualifications"),
        check=lambda request: request.user.is_authenticated,
        icon="certificate",
        weight=1,
    ),
)


Menu.add_item(
    "main",
    MenuItem(
        "Jobs",
        reverse("job_list"),
        check=_can_use_job_list,
        icon="cubes",
        weight=1,
    ),
)

Menu.add_item(
    "main",
    MenuItem(
        "Scheduler",
        reverse("view_scheduler"),
        check=lambda request: request.user.is_authenticated,
        icon="calendar",
        # perm='jobtracker.view_scheduler',
        weight=2,
    ),
)

Menu.add_item(
    "main",
    PermMenuItem(
        "Clients",
        reverse("client_list"),
        check=lambda request: request.user.is_authenticated,
        icon="handshake",
        perm="jobtracker.view_client",
        weight=3,
    ),
)


# ---------------------------------------------------------------------------
# Operations menu — grouped into sub-menus (second layer). Each group's
# visibility (perms / always / visible_check) mirrors its children's own checks
# so a group never appears empty. Add new ops items to the relevant group's
# ``children`` tuple rather than as a flat ``add_item("ops", ...)``.
# ---------------------------------------------------------------------------

Menu.add_item(
    "ops",
    GroupMenuItem(
        "People & Teams",
        "#",
        icon="users",
        weight=1,
        always=True,  # "Manage Leave" is open to every authenticated user
        children=(
            PermMenuItem(
                "Teams", reverse("team_list"), icon="people-group",
                perm="jobtracker.view_team", weight=1,
            ),
            MenuItem(
                "Organisational Units", reverse("organisationalunit_list"),
                icon="building", weight=2, check=_can_view_units,
            ),
            MenuItem(
                "Manage Leave", reverse("manage_leave"),
                icon="person-walking-arrow-right", weight=3, check=_auth,
            ),
            PermMenuItem(
                "Manage Holidays", reverse("holiday_list"), icon="umbrella-beach",
                perm="chaotica_utils.manage_holidays", weight=4,
            ),
            PermMenuItem(
                "Manage Job Levels", reverse("job_level_list"),
                icon="money-bill-trend-up", perm="chaotica_utils.manage_holidays",
                weight=5,
            ),
        ),
    ),
)

Menu.add_item(
    "ops",
    GroupMenuItem(
        "Capability & Catalogue",
        "#",
        icon="sitemap",
        weight=2,
        perms=[
            "jobtracker.view_skill",
            "jobtracker.view_service",
            "jobtracker.view_qualification",
            "jobtracker.manage_scoping",
        ],
        children=(
            PermMenuItem(
                "Skills", reverse("skill_list"), icon="readme",
                icon_prefix="fab fa-", perm="jobtracker.view_skill", weight=1,
            ),
            PermMenuItem(
                "Services", reverse("service_list"), icon="laptop-code",
                perm="jobtracker.view_service", weight=2,
            ),
            PermMenuItem(
                "Qualifications", reverse("qualification_list"), icon="certificate",
                perm="jobtracker.view_qualification", weight=3,
            ),
            PermMenuItem(
                "Scoping Templates", reverse("scoping_template_list"),
                icon="ruler-combined", perm="jobtracker.manage_scoping", weight=4,
            ),
        ),
    ),
)

Menu.add_item(
    "ops",
    GroupMenuItem(
        "Delivery",
        "#",
        icon="diagram-project",
        weight=3,
        perms=[
            "jobtracker.view_project",
            "jobtracker.view_workflowtask",
        ],
        children=(
            PermMenuItem(
                "Projects", reverse("project_list"), icon="diagram-project",
                perm="jobtracker.view_project", weight=1,
            ),
            PermMenuItem(
                "Workflow Checklists", reverse("wf_tasks_list"), icon="list-check",
                perm="jobtracker.view_workflowtask", weight=2,
            ),
        ),
    ),
)

Menu.add_item(
    "ops",
    GroupMenuItem(
        "Billing & Rates",
        "#",
        icon="receipt",
        weight=4,
        perms=["jobtracker.view_billingcode"],
        visible_check=lambda request: can_view_any_lcr(request.user),
        children=(
            PermMenuItem(
                "Billing Codes", reverse("billingcode_list"), icon="receipt",
                perm="jobtracker.view_billingcode", weight=1,
            ),
            PermMenuItem(
                "Billing Analytics", reverse("billingcode_analytics"),
                icon="chart-pie", perm="jobtracker.view_billingcode", weight=2,
            ),
            MenuItem(
                "Loaded Cost Rates", reverse("lcr_list"), icon="sterling-sign",
                weight=3, check=lambda request: can_view_any_lcr(request.user),
            ),
        ),
    ),
)
